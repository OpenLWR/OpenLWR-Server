from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from server import devices
from simulation.device_types import Indicator, SBMSelector, AnnunciatorBoard, Pushbutton, Gauge, Pushbutton
from simulation.columbia.fluid import Pump, Valve, CheckValve, Pipe, TankRect, TankCylinder, Header, ElectricalMotor, AirOperator, Atmosphere, FluidRegistry, BoilerTank
from simulation.columbia.electrical.electrical_ac import DHPBreaker, MCCBucket
import numpy as np

class RPSLogic:
    channel_1_trip = False #these latch
    channel_2_trip = False

    trip = False

    timer_shutdown = -1

    trips_channel_1 = { #latched in
        "MODE_SWITCH" : False,
    }

    def TripChannel1(self):
        self.channel_1_trip = True

    def TripChannel2(self):
        self.channel_2_trip = True

    def ResetScram(self):
        #TODO: scram reset permissives
        self.channel_1_trip = False
        self.channel_2_trip = False

    def CheckTrips(self):


        if self.channel_1_trip or self.channel_2_trip:
            self.trip = True
        else:
            self.trip = False

class RPSModuleData(SimulationModuleData):
    RPSA:RPSLogic
    RPSB:RPSLogic
    REACTOR_MODE_SWITCH:SBMSelector

class RPS(SimulationModule):
    def __init__(self):
        super().__init__()

        self._data = RPSModuleData()

        self._data.RPSA = RPSLogic()
        self._data.RPSB = RPSLogic()

        self._data.REACTOR_MODE_SWITCH = SBMSelector("REACTOR_MODE_SWITCH",0)

        self.MAN_SCRAM_A1 = Pushbutton("MAN_SCRAM_A1")
        self.MAN_SCRAM_A2 = Pushbutton("MAN_SCRAM_A2")

        self.MAN_SCRAM_B1 = Pushbutton("MAN_SCRAM_B1")
        self.MAN_SCRAM_B2 = Pushbutton("MAN_SCRAM_B2")

        self.SCRAM_RESET_A = Pushbutton("SCRAM_RESET_A")
        self.SCRAM_RESET_B = Pushbutton("SCRAM_RESET_B")

        devices.REGISTRY.add_device(self.MAN_SCRAM_A1)
        devices.REGISTRY.add_device(self.MAN_SCRAM_A2)
        devices.REGISTRY.add_device(self.MAN_SCRAM_B1)
        devices.REGISTRY.add_device(self.MAN_SCRAM_B2)

        devices.REGISTRY.add_device(self.SCRAM_RESET_A)
        devices.REGISTRY.add_device(self.SCRAM_RESET_B)

    def OnSimulationStart(self, world):
        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")

        self.RPSBusA = AcPower.Conductors["71"] #TODO: replace with real RPS bus and MG sets

        self.RPSBusB = AcPower.Conductors["81"] #TODO: replace with real RPS bus and MG sets

        super().OnSimulationStart(world)

    def OnRegister(self,world:SimulationContext) -> None:

        world.SimulationStateRegistry.SetState("RPS",self._data)

    def OnTick(self,world:SimulationContext,ctx:TickContext) -> None:
        delta = ctx.Delta

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")

        CRD = world.SimulationStateRegistry.GetState("CRD")

        Annnunciators = world.SimulationStateRegistry.GetState("Annunciators")

        P603_A7:AnnunciatorBoard
        P603_A7 = Annnunciators.P603_A7

        if self.MAN_SCRAM_A1.get_field_by_id(0).value == True:
            self._data.RPSA.TripChannel1()

        if self.MAN_SCRAM_A2.get_field_by_id(0).value == True:
            self._data.RPSA.TripChannel2()

        if self.MAN_SCRAM_B1.get_field_by_id(0).value == True:
            self._data.RPSB.TripChannel1()

        if self.MAN_SCRAM_B2.get_field_by_id(0).value == True:
            self._data.RPSB.TripChannel2()

        if self.SCRAM_RESET_A.get_field_by_id(0).value == True:
            self._data.RPSA.ResetScram()

        if self.SCRAM_RESET_B.get_field_by_id(0).value == True:
            self._data.RPSB.ResetScram()

        self._data.RPSA.CheckTrips()
        self._data.RPSB.CheckTrips()

        P603_A7.set_signal_annunciator_by_string("REACTORSCRAMA1ANDB1LOGIC",self._data.RPSA.channel_1_trip and self._data.RPSB.channel_1_trip)

        P603_A7.set_signal_annunciator_by_string("HALFSCRAMSYSTEMA",self._data.RPSA.trip)

        CRD.ScramSignal = self._data.RPSA.trip and self._data.RPSB.trip



    
        