from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from server import devices
from simulation.device_types import Indicator, SBMSelector, AnnunciatorBoard, Pushbutton, Gauge
from simulation.columbia.fluid import Pump, Valve, CheckValve, Pipe, TankRect, TankCylinder, Header, ElectricalMotor, AirOperator, Atmosphere, FluidRegistry, BoilerTank
from simulation.columbia.electrical.electrical_ac import DHPBreaker, MCCBucket
from simulation.columbia.reactor import ACCUMULATOR_FULL_PSIG, ACCUMULATOR_PRECHARGE_PSIG
import numpy as np

PA_PER_PSI = 6894.757
IN3_PER_KG = 61.13                # water at about 20 C
# Diameter of one orifice standing in for CRD-RO-8. Passes about 200 gpm from a
# 1400 psig charging header into empty accumulators.
CHARGING_ORIFICE_M = 0.0123

def psig(pascals):
    return pascals / PA_PER_PSI - 14.696

class ScramDischargeVolume(TankCylinder):
    """Catches the water scrammed rods push out. Isolates on a scram and drains after reset."""
    def __init__(self, under_piston, drain_to):
        super().__init__(0.762, 2.57, 0, False)  # upright, 310 gal, about 3.3 gal per rod
        self.V10, self.V180 = Valve(0.0254), Valve(0.0254)  # vents
        self.V11, self.V181 = Valve(0.0508), Valve(0.0508)  # drains
        self.SealLeakage = Valve(0.0075, 0)  # past the drive piston seals of scrammed rods

        self.connect_outlet(self.V10, self.height)
        self.V10.connect_output(self.V180)
        drain_to.connect_inlet(self.V180)
        self.connect_outlet(self.V11)
        self.V11.connect_output(self.V181)
        drain_to.connect_inlet(self.V181)
        under_piston.connect_outlet(self.SealLeakage)
        self.connect_inlet(self.SealLeakage, self.height)
        self.since_reset = 120.0

    def Update(self, delta, scram, fraction_scrammed):
        self.since_reset = 0.0 if scram else self.since_reset + delta
        # inboard valves shut first, and V-11 stays shut for 2 minutes after a reset
        for valve, seconds, is_open in ((self.V10, 3, not scram), (self.V180, 5, not scram),
                                        (self.V11, 3, self.since_reset >= 120), (self.V181, 5, not scram)):
            valve.set_percent_open(valve.percent_open + (100 if is_open else -100) * delta / seconds)
        self.SealLeakage.set_percent_open(100 * fraction_scrammed)

class Indicator(devices.DeviceBase):
    def __init__(self, name: str):
        super().__init__(device_type="Indicator",name=name)
        self._fields = [devices.DeviceField("Lit",0,False)]


class CRD(SimulationModule):
    def __init__(self):
        super().__init__()

        self._data = SimulationModuleData()

        self.CRD_HS_P1A = SBMSelector("CRD_P_1A",1)
        self.CRD_P1A_OPEN = Indicator("CRD_P_1A_OPEN")
        self.CRD_P1A_CLOSED = Indicator("CRD_P_1A_CLOSED")
        devices.REGISTRY.add_device(self.CRD_HS_P1A)
        devices.REGISTRY.add_device(self.CRD_P1A_OPEN)
        devices.REGISTRY.add_device(self.CRD_P1A_CLOSED)

        self.CRD_HS_V3 = SBMSelector("CRD_V_3",1)
        self.CRD_V3_OPEN = Indicator("CRD_V_3_OPEN")
        self.CRD_V3_CLOSED = Indicator("CRD_V_3_CLOSED")
        devices.REGISTRY.add_device(self.CRD_HS_V3)
        devices.REGISTRY.add_device(self.CRD_V3_OPEN)
        devices.REGISTRY.add_device(self.CRD_V3_CLOSED)

        self.CRD_SYSTEM_FLOW = Gauge("CRD_SYSTEM_FLOW")
        self.CHARGE_HEADER_PRESSURE = Gauge("CHARGE_HEADER_PRESSURE")
        self.RPV_PRESSURE = Gauge("RCIC_PUMP_FLOW")
        self.RPV_LEVEL = Gauge("RCIC_TURBINE_SPEED")

        devices.REGISTRY.add_device(self.CRD_SYSTEM_FLOW)
        devices.REGISTRY.add_device(self.CHARGE_HEADER_PRESSURE)
        devices.REGISTRY.add_device(self.RPV_PRESSURE)
        devices.REGISTRY.add_device(self.RPV_LEVEL)

    def OnSimulationStart(self, world):
        super().OnSimulationStart(world)
        Registry:FluidRegistry
        Registry = world.SimulationStateRegistry.GetState("Fluid").REGISTRY

        Registry.register(self.CRD_Suction, self.CRD_P_1A,self.CRD_V_3, self.CRD_Charging, self.HCU_ScramInlet,
                          self.CRDM_BallChecks, self.CRDM_CoolingOrifices)
        for sdv in self._data.SDVs:
            Registry.register(sdv.V10, sdv.V11, sdv.SealLeakage)
        self.Rods = [rod for row in world.SimulationStateRegistry.GetState("reactor").State.reactor_matrix
                     for rod in row if rod != 0]
        self.Charging = []  # rods taking charging water

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")

        AcPower.Breakers["CRD-CB-1A"] = DHPBreaker(AcPower.Conductors["7"],self.CRD_M_1A.electrical_load,False,self.CRD_HS_P1A,self.CRD_P1A_OPEN,self.CRD_P1A_CLOSED)

        #TODO: real power source, real overcurrent setpoints
        AcPower.Breakers["CRD-MO-3"] = MCCBucket(AcPower.Conductors["71"],self.CRD_V_M_3.electrical_load,False,overload_setpoint=2.5,disconnect_trip_setpoint=20)

    def OnRegister(self,world:SimulationContext) -> None:

        self._data.CondStorageTankA = TankCylinder(14, 10, 100000, True)
        self._data.RPV = BoilerTank(6.3754, 20.32, 427721.36, False) #assume 800 inches high
        
        self.DischargeHeader = Header(0.0508, 5, 0, False,start_full=True)
        self.SuctionHeader = Header(0.0508, 5, 0, False,start_full=True)
        #self.HighPointVent = Valve(0.02, 0)
        self.Atmosphere = Atmosphere()
 
        #self.DischargeHeader.connect_outlet(self.HighPointVent, 0.0508)
        #self.HighPointVent.connect_output(self.Atmosphere)

        self.CRD_V_M_3 = ElectricalMotor(1780,480,60,1.5)
        self.CRD_V_3 = Valve(0.0508, 100,self.CRD_V_M_3,300)
 
        self.CRD_M_1A = ElectricalMotor(1780,4160,60,250)
        self.CRD_P_1A = Pump(12.618, 9652660, self.CRD_M_1A, 0.0508)
        self.CRD_Suction = Pipe(0.1016)
        self.CRD_P_1A_SuctionIsolation = Valve(0.0508, 100)
 
        self._data.CondStorageTankA.connect_outlet(self.CRD_Suction)
        self.SuctionHeader.connect_inlet(self.CRD_Suction)
        self.SuctionHeader.connect_outlet(self.CRD_P_1A_SuctionIsolation)
        self.CRD_P_1A.connect_input(self.CRD_P_1A_SuctionIsolation)
        self.CRD_P_1A.connect_output(self.DischargeHeader)

        self.DischargeHeader.connect_inlet(self.CRD_P_1A)
        self.DischargeHeader.connect_outlet(self.CRD_V_3)
        self._data.RPV.connect_inlet(self.CRD_V_3, 0)

        # All 185 accumulators share one charging line. Its far end is held at
        # their average pressure, and the water that arrives is shared out in OnTick.
        self.CRD_Charging = CheckValve(CHARGING_ORIFICE_M, 0)
        self.AccumulatorWater = Atmosphere()
        self.DischargeHeader.connect_outlet(self.CRD_Charging)
        self.AccumulatorWater.connect_inlet(self.CRD_Charging)
        self._charged_kg = 0.0

        # The space under all the drive pistons. Charging water enters through open scram
        # valves, and reactor water through the ball checks whenever its pressure is higher.
        # Whichever is there leaks up past the piston seals to the SDVs. Extra charging
        # water goes out through the drives' cooling orifices to the RPV.
        self.UnderPiston = Header(0.5, 5, 0, False, start_full=True)
        self.HCU_ScramInlet = CheckValve(CHARGING_ORIFICE_M, 0)
        self.DischargeHeader.connect_outlet(self.HCU_ScramInlet)
        self.UnderPiston.connect_inlet(self.HCU_ScramInlet)
        self.CRDM_BallChecks = CheckValve(0.05)
        self._data.RPV.connect_outlet(self.CRDM_BallChecks)
        self.UnderPiston.connect_inlet(self.CRDM_BallChecks)
        self.CRDM_CoolingOrifices = Pipe(0.0227)  # 63 gpm at about 7 psid
        self.UnderPiston.connect_outlet(self.CRDM_CoolingOrifices)
        self._data.RPV.connect_inlet(self.CRDM_CoolingOrifices)

        # Scram discharge volumes. Each has two vent and two drain valves in series.
        self.EquipmentDrain = Atmosphere() #eventually go to radwaste
        self._data.SDVs = [ScramDischargeVolume(self.UnderPiston, self.EquipmentDrain) for _ in range(2)]

        self._data.ScramSignal = False  # RPS sets True to scram, False to reset

        world.SimulationStateRegistry.SetState("CRD",self._data)

    def UpdateScramWater(self, delta: float) -> None:
        # share out the charging water that arrived since last tick
        water = (self.AccumulatorWater.mass - self._charged_kg) * IN3_PER_KG
        self._charged_kg = self.AccumulatorWater.mass
        for rod in self.Charging:
            rod.MoveAccumulatorWater(water / len(self.Charging))

        # line up the charging water for the next fluid tick
        self.Charging = [rod for rod in self.Rods if not rod.scrammed
                         and rod.accumulator_press < ACCUMULATOR_FULL_PSIG - 1]
        if self.Charging:
            average = sum(max(rod.accumulator_press, ACCUMULATOR_PRECHARGE_PSIG)
                          for rod in self.Charging) / len(self.Charging)
            self.AccumulatorWater.pressure = (average + 14.696) * PA_PER_PSI
        self.CRD_Charging.set_percent_open(100 * len(self.Charging) / len(self.Rods))
        self.HCU_ScramInlet.set_percent_open(100 * sum(rod.scrammed for rod in self.Rods) / len(self.Rods))

        for i, sdv in enumerate(self._data.SDVs):
            bank = [rod.scrammed for rod in self.Rods if rod.sdv == i]
            sdv.Update(delta, self._data.ScramSignal, sum(bank) / len(bank))

    def OnTick(self,world:SimulationContext,ctx:TickContext) -> None:
        delta = ctx.Delta

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")
    
        #if self.CRD_HS_P1A.get_field_by_id(0).value == 0:
            #FluidRegistry.get_pump("CRD-P-1A").stop()
        #elif self.CRD_HS_P1A.get_field_by_id(0).value  == 2:
            #FluidRegistry.get_pump("CRD-P-1A").start()

        if self.CRD_HS_V3.get_field_by_id(0).value == 0:
            self.CRD_V_3.direction = -1
            AcPower.Breakers["CRD-MO-3"].SetCoilDemand(True)
        elif self.CRD_HS_V3.get_field_by_id(0).value == 2:
            self.CRD_V_3.direction = 1
            AcPower.Breakers["CRD-MO-3"].SetCoilDemand(True)
        else:
            AcPower.Breakers["CRD-MO-3"].SetCoilDemand(False)

        self.CRD_V3_CLOSED.set_field_value(0,self.CRD_V_3.get_percent_open()<100)
        self.CRD_V3_OPEN.set_field_value(0,self.CRD_V_3.get_percent_open()>0)

        self.UpdateScramWater(delta)

        self.CHARGE_HEADER_PRESSURE.set_field_value(0,np.double(psig(self.DischargeHeader.pressure*0.1)))
        self.CRD_SYSTEM_FLOW.set_field_value(0,np.double(self.CRD_P_1A.flow_m3s*15850.323))

        self.RPV_PRESSURE.set_field_value(0,np.double((self._data.RPV.pressure/6895) - 14.7))
        self.RPV_LEVEL.set_field_value(0,np.double((self._data.RPV.get_level_m()*39.3701)-527.5))