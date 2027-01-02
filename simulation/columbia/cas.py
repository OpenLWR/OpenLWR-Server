from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from server import devices
from simulation.device_types import Indicator, SBMSelector, AnnunciatorBoard, Pushbutton, Gauge
from simulation.columbia.fluid import Valve, Pipe, TankRect, TankCylinder, Header, ElectricalMotor, AirOperator, Atmosphere, FluidRegistry, Compressor, CheckValve, ReliefValve, AirOperator, Solenoid
from simulation.columbia.electrical.electrical_ac import DHPBreaker, MCCBucket
import numpy as np


class CAS(SimulationModule):
    def __init__(self):
        super().__init__()

        self.CAS_HS_1A = SBMSelector("CAS_C_1A",2) #this one starts in 2 because it always runs
        self.CAS_C_1AClosed = Indicator("CAS_C_1AClosed")
        self.CAS_C_1AOpen = Indicator("CAS_C_1AOpen")
        self.CAS_C_1AUnloaded = Indicator("CAS_C_1AUnloaded")

        self.CONTROL_AIR_PRESSURE = Gauge("CONTROL_AIR_PRESSURE")

        devices.REGISTRY.add_device(self.CAS_HS_1A)
        devices.REGISTRY.add_device(self.CAS_C_1AClosed)
        devices.REGISTRY.add_device(self.CAS_C_1AOpen)
        devices.REGISTRY.add_device(self.CAS_C_1AUnloaded)

        devices.REGISTRY.add_device(self.CONTROL_AIR_PRESSURE)

        self._data = SimulationModuleData()

    def OnSimulationStart(self, world):
        super().OnSimulationStart(world)
        Registry:FluidRegistry
        Registry = world.SimulationStateRegistry.GetState("Fluid").REGISTRY

        self.Atmosphere.connect_outlet(self.CAS_FCV_3A)
        self.CAS_C_1A.connect_input(self.CAS_FCV_3A)
        self.CAS_AR_1A.connect_inlet(self.CAS_C_1A,1)

        self.CAS_AR_1A.connect_outlet(self.CAS_RV_118A,4.14)
        self.CAS_RV_118A.connect_output(self.Atmosphere)

        self.CAS_AR_1A.connect_outlet(self.CAS_V_284A,4.14)

        self._data.CAS_MAIN_HEADER.connect_inlet(self.CAS_V_284A)

        Registry.register(self.CAS_C_1A,self.CAS_RV_118A,self.CAS_V_284A)

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")
        
        #TODO: real power source, real overcurrent setpoints
        AcPower.Breakers["CAS-CB-1A"] = MCCBucket(AcPower.Conductors["71"],self.CAS_M_C1A.electrical_load,False,overload_setpoint=170,disconnect_trip_setpoint=1360)

        self.CAS_FCV_3A_OperatorSv.connect(AcPower.Conductors["71"])

    def OnRegister(self,world:SimulationContext) -> None:

        self.Atmosphere = Atmosphere()

        self.CAS_M_C1A = ElectricalMotor(1780,480,60,100)
        self.CAS_C_1A = Compressor(179,758423,self.CAS_M_C1A)

        self.CAS_AR_1A = TankCylinder(0.914,4.14,0,False)
        self.CAS_RV_118A = ReliefValve(0.4,965266)

        self.CAS_FCV_3A_OperatorSv = Solenoid()
        self.CAS_FCV_3A_Operator = AirOperator([self.CAS_FCV_3A_OperatorSv],self.CAS_AR_1A,1.5,1.5,True)
        self.CAS_FCV_3A = Valve(0.5,1,self.CAS_FCV_3A_Operator) #unloader

        #Skip the dryers

        self.CAS_V_284A = CheckValve(0.15,100)

        self._data.CAS_MAIN_HEADER = Header(0.15,50,0,False)

        self.CAS_C_1A_Unload = False


        self.StandbyAirCompStart = False

        world.SimulationStateRegistry.SetState("CAS",self._data)
        
    def OnTick(self,world:SimulationContext,ctx:TickContext) -> None:
        delta = ctx.Delta

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")

        CAS_AR_1A_Press = self.CAS_AR_1A.pressure/6895 - 14.7

        if CAS_AR_1A_Press > 115:
            self.CAS_C_1A_Unload = True
        elif CAS_AR_1A_Press < 105:
            self.CAS_C_1A_Unload = False

        self.CAS_FCV_3A_OperatorSv.SetCoilDemand(self.CAS_C_1A_Unload) #fails open, so energize to unload

        if self.CAS_HS_1A.get_field_by_id(0).value == 0:
            AcPower.Breakers["CAS-CB-1A"].SetCoilDemand(False)
        elif self.CAS_HS_1A.get_field_by_id(0).value == 1: 
            AcPower.Breakers["CAS-CB-1A"].SetCoilDemand(self.StandbyAirCompStart)
        elif self.CAS_HS_1A.get_field_by_id(0).value == 2:
            AcPower.Breakers["CAS-CB-1A"].SetCoilDemand(True)

        self.CAS_C_1AClosed.set_field_value(0,AcPower.Breakers["CAS-CB-1A"].ClosedIndicator())
        self.CAS_C_1AOpen.set_field_value(0,AcPower.Breakers["CAS-CB-1A"].OpenIndicator())
        self.CAS_C_1AUnloaded.set_field_value(0,self.CAS_C_1A_Unload)

        self.CONTROL_AIR_PRESSURE.set_field_value(0,np.double(self._data.CAS_MAIN_HEADER.pressure/6895 - 14.7))

    


        
        

        






