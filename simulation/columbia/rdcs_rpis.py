from server.simulation import simulation
from server import devices
from simulation.device_types import Pushbutton, DeviceFCD, DeviceRodSelect, Indicator
from enum import Enum
from simulation.columbia.reactor import FuelAssembly, ACCUMULATOR_FULL_PSIG
from simulation.columbia.crd import psig, IN3_PER_KG
import json
import math

# Scram drive, fitted to Figure 11 of SD000142
SCRAM_DELAY = 0.25          # seconds from scram signal to rod motion
AREA_UNDER = 4.0            # in^2 of drive piston pushing the rod in
AREA_OVER = 1.2             # in^2 the SDV pushes back on; the reactor gets the rest
ROD_LOAD = 380.0            # lbf, weight and friction
ACCUMULATOR_SPEED = 1.45    # in/s per sqrt(lbf)
REACTOR_SPEED = 1.75
ACCUMULATOR_BLEED = 20.0    # seconds, time constant for leftover pressure to bleed off
ACCUMULATOR_LOW_PSIG = 990.0
INCHES_PER_NOTCH = 3.0

class RPIS(simulation.SimulationModule):
    def __init__(self):
        super().__init__()

        self.Selected_Rod = "42-07"

        self.Withdraw_Pushed = False
        self.Last_Insert_Time = 0
        self.Scram_Signal = False
        self.Accum_Acknowledged = set()  # rods whose accumulator trouble has been acknowledged

        # RMCS I&C


        self.RMCS_WITHDRAW = Pushbutton("RMCS_WITHDRAW",False)
        self.RMCS_INSERT = Pushbutton("RMCS_INSERT",False)
        self.RMCS_WITHDRAW_CONT = Pushbutton("RMCS_WITHDRAW_CONT",False)
        self.RMCS_INSERT_CONT = Pushbutton("RMCS_INSERT_CONT",False)

        self.RMCS_DRIFT_TEST = Pushbutton("RMCS_DRIFT_TEST",False)
        self.RMCS_DRIFT_RESET = Pushbutton("RMCS_DRIFT_RESET",False)

        self.RMCS_ACCUM_ACK = Pushbutton("RMCS_ACCUM_ACK",False)

        self.RMCS_VALVE_SELECT = Pushbutton("RMCS_VALVE_SELECT",False)

        """self.RMCS_LAMP_WITHDRAW = Indicator("RMCS_LAMP_WITHDRAW")
        self.RMCS_LAMP_INSERT = Indicator("RMCS_LAMP_INSERT")
        self.RMCS_LAMP_SETTLE = Indicator("RMCS_LAMP_SETTLE")
        self.RMCS_LAMP_WITHDRAW_CONT = Indicator("RMCS_LAMP_WITHDRAW_CONT")

        self.RMCS_LAMP_INSERT_BLOCK = Indicator("RMCS_LAMP_INSERT_BLOCK")
        self.RMCS_LAMP_WITHDRAW_BLOCK = Indicator("RMCS_LAMP_WITHDRAW_BLOCK")

        self.RMCS_LAMP_DATA_FAULT = Indicator("RMCS_LAMP_DATA_FAULT")

        self.RMCS_LAMP_ROD_BYPASSED = Indicator("RMCS_LAMP_ROD_BYPASSED")
        self.RMCS_LAMP_ACTIVITY_CONTROLS_DISAG = Indicator("RMCS_LAMP_ACTIVITY_CONTROLS_DISAG")

        self.RMCS_LAMP_SELECT_BLOCK = Indicator("RMCS_LAMP_SELECT_BLOCK")

        self.RMCS_LAMP_A_SELECT = Indicator("RMCS_LAMP_A_SELECT")
        self.RMCS_LAMP_B_SELECT = Indicator("RMCS_LAMP_B_SELECT")"""

        self.ROD_SELECT = DeviceRodSelect("ROD_SELECT")

        devices.REGISTRY.add_device(self.RMCS_WITHDRAW)
        devices.REGISTRY.add_device(self.RMCS_INSERT)
        devices.REGISTRY.add_device(self.RMCS_WITHDRAW_CONT)
        devices.REGISTRY.add_device(self.RMCS_INSERT_CONT)
        devices.REGISTRY.add_device(self.RMCS_DRIFT_TEST)
        devices.REGISTRY.add_device(self.RMCS_DRIFT_RESET)
        devices.REGISTRY.add_device(self.RMCS_ACCUM_ACK)
        devices.REGISTRY.add_device(self.RMCS_VALVE_SELECT)

        devices.REGISTRY.add_device(self.ROD_SELECT)

        #RPIS I&C

        self.FCD = DeviceFCD("FullCoreDisplay")
        devices.REGISTRY.add_device(self.FCD)

    def UpdateScram(self, rods, crd, delta):
        """Drive scrammed rods in. For one rod, just set its scrammed to True or False."""
        if crd.ScramSignal != self.Scram_Signal:
            self.Scram_Signal = crd.ScramSignal
            for rod in rods:
                rod.scrammed = self.Scram_Signal

        reactor_psig = psig(crd.RPV.pressure)
        sdv_psig = [psig(sdv.pressure) for sdv in crd.SDVs]

        for rod in rods:
            if not rod.scrammed:
                if rod.scram_time > 0:  # just reset: settle out to the next even notch
                    rod.SetPosition(2 * math.ceil(rod.notch / 2))
                    rod.scram_time = 0.0
                continue

            rod.scram_time += delta
            moving = min(delta, rod.scram_time - SCRAM_DELAY)
            if moving <= 0:
                continue

            # The accumulator pushes, unless reactor pressure through the ball check pushes harder
            against = ((AREA_UNDER - AREA_OVER) * reactor_psig
                       + AREA_OVER * sdv_psig[rod.sdv] + ROD_LOAD)
            press = min(rod.accumulator_press, ACCUMULATOR_FULL_PSIG)
            by_accumulator = ACCUMULATOR_SPEED * math.sqrt(max(AREA_UNDER * press - against, 0))
            by_reactor = REACTOR_SPEED * math.sqrt(max(AREA_UNDER * reactor_psig - against, 0))

            left = rod.notch * INCHES_PER_NOTCH
            buffer = min(max(left / 6, 0.15), 1)  # slows over the last 6 inches
            travel = min(max(by_accumulator, by_reactor) * buffer * moving, left)
            if travel > 0:
                rod.SetPosition((left - travel) / INCHES_PER_NOTCH)
                crd.SDVs[rod.sdv].add_fluid(AREA_OVER * travel / IN3_PER_KG)

            if travel > 0 and by_accumulator >= by_reactor:
                rod.MoveAccumulatorWater(-AREA_UNDER * travel)
            elif rod.accumulator_press > reactor_psig:
                rod.accumulator_press += ((reactor_psig - rod.accumulator_press)
                                          * (1 - math.exp(-moving / ACCUMULATOR_BLEED)))

    def OnTick(self,world:simulation.SimulationContext,ctx:simulation.TickContext):
        reactor = world.SimulationStateRegistry.GetState("reactor").State
        rods = [r for row in reactor.reactor_matrix for r in row if r != 0]
        self.UpdateScram(rods, world.SimulationStateRegistry.GetState("CRD"), ctx.Delta)

        self.Selected_Rod = self.ROD_SELECT.get_field_by_id(0).value

        if self.RMCS_WITHDRAW.get_field_by_id(0).value == True:
            if self.Withdraw_Pushed == False and self.Selected_Rod != "":
                rod : FuelAssembly

                #temporary
                rod_x_absolute,rod_y_absolute = self.Selected_Rod.split("-")

                rod_x = (int(rod_x_absolute)-2) // 4

                rod_y = int((14) - (int(rod_y_absolute)-3) // 4)

                rod = reactor.reactor_matrix[rod_y][rod_x]

                if rod.notch < 48 and not rod.scrammed:

                    rod.SetPosition(rod.notch + 2)

            self.Withdraw_Pushed = True
        else:
            self.Withdraw_Pushed = False

        if self.RMCS_WITHDRAW_CONT.get_field_by_id(0).value == True:
            for c in reactor.reactor_matrix:
                for r in c:
                    if r != 0 and not r.scrammed:
                        r.SetPosition(r.notch+2)

        if self.RMCS_INSERT_CONT.get_field_by_id(0).value == True:

            for c in reactor.reactor_matrix:
                for r in c:
                    if r != 0 and not r.scrammed:
                        r.SetPosition(r.notch-2)


        if self.RMCS_INSERT.get_field_by_id(0).value == True:
            if self.Selected_Rod != "" and ctx.Elapsed - self.Last_Insert_Time > 1:
                rod : FuelAssembly
        
                #temporary
                rod_x_absolute,rod_y_absolute = self.Selected_Rod.split("-")
        
                rod_x = (int(rod_x_absolute)-2) // 4
                
                rod_y = int((14) - (int(rod_y_absolute)-3) // 4)
        
                rod = reactor.reactor_matrix[rod_y][rod_x]

                if rod.notch > 0 and not rod.scrammed:
        
                    rod.SetPosition(rod.notch - 2)
                    self.Last_Insert_Time = ctx.Elapsed
            

        accum_trouble = {r.rod_name for r in rods if r.accumulator_press < ACCUMULATOR_LOW_PSIG}
        # an acknowledgement lasts until that rod's trouble clears
        self.Accum_Acknowledged &= accum_trouble
        if self.RMCS_ACCUM_ACK.get_field_by_id(0).value == True:
            self.Accum_Acknowledged |= accum_trouble

        scram_lights = {}
        accum_lights = {}
        accum_ack_lights = {}
        fullin = {}
        fullout = {}
        drift = {}

        for c in reactor.reactor_matrix:
            for r in c:
                if type(r) != int:
                    scram_lights[r.rod_name] = r.scrammed
                    accum_lights[r.rod_name] = r.rod_name in accum_trouble
                    accum_ack_lights[r.rod_name] = r.rod_name in self.Accum_Acknowledged
                    fullin[r.rod_name] = r.notch <= 0
                    fullout[r.rod_name] = r.notch >= 48
                    drift[r.rod_name] = False

        self.FCD.set_field_value(2,json.dumps(scram_lights))
        self.FCD.set_field_value(3,json.dumps(accum_lights))
        self.FCD.set_field_value(4,json.dumps(accum_ack_lights))
        self.FCD.set_field_value(5,json.dumps(fullin))
        self.FCD.set_field_value(6,json.dumps(fullout))
        self.FCD.set_field_value(7,json.dumps(drift))

        self.FCD.set_field_value(8,self.Selected_Rod)