from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from server import devices
from simulation.device_types import Indicator, SBMSelector, AnnunciatorBoard, Pushbutton, Gauge, SBMBreaker
from simulation.columbia.fluid import Pump, Valve, Pipe, TankRect, TankCylinder, Header, ElectricalMotor, AirOperator, Solenoid, Atmosphere, FluidRegistry, BoilerTank
from simulation.columbia.electrical.electrical_ac import DHPBreaker, MCCBucket
import numpy as np

class Indicator(devices.DeviceBase):
    def __init__(self, name: str):
        super().__init__(device_type="Indicator",name=name)
        self._fields = [devices.DeviceField("Lit",0,False)]


class Condensate(SimulationModule):
    def __init__(self):
        super().__init__()

        self.COND_HS_1A = SBMBreaker("COND_P_1A",2,1) #no PTL
        self.COND_P_1A_Closed = Indicator("COND_P_1A_Closed")
        self.COND_P_1A_Open = Indicator("COND_P_1A_Open")

        self.COND_HS_2A = SBMBreaker("COND_P_2A",2,1) #no PTL
        self.COND_P_2A_Closed = Indicator("COND_P_2A_Closed")
        self.COND_P_2A_Open = Indicator("COND_P_2A_Open")

        devices.REGISTRY.add_device(self.COND_HS_1A)
        devices.REGISTRY.add_device(self.COND_P_1A_Closed)
        devices.REGISTRY.add_device(self.COND_P_1A_Open)

        devices.REGISTRY.add_device(self.COND_HS_2A)
        devices.REGISTRY.add_device(self.COND_P_2A_Closed)
        devices.REGISTRY.add_device(self.COND_P_2A_Open)

        self._data = SimulationModuleData()

    def OnSimulationStart(self, world):
        super().OnSimulationStart(world)
        Registry:FluidRegistry
        Registry = world.SimulationStateRegistry.GetState("Fluid").REGISTRY

        self._data.COND_HX_9.connect_outlet(self._data.CondSuction)
        self._data.CondensateSuctionHeader.connect_inlet(self._data.CondSuction)

        self._data.CondensateSuctionHeader.connect_outlet(self._data.COND_P_1A)
        self._data.BoosterSuctionHeader.connect_inlet(self._data.COND_P_1A)

        self._data.BoosterSuctionHeader.connect_outlet(self._data.COND_P_2A)
        self._data.BoosterDischargeHeader.connect_inlet(self._data.COND_P_2A)

        Registry.register(self._data.CondSuction,self._data.COND_P_1A,self._data.COND_P_2A)

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")

        AcPower.Breakers["COND-CB-1A"] = DHPBreaker(AcPower.Conductors["1"],self._data.COND_M_P1A.electrical_load,False,self.COND_HS_1A,self.COND_P_1A_Open,self.COND_P_1A_Closed)
        AcPower.Breakers["COND-CB-2A"] = DHPBreaker(AcPower.Conductors["1"],self._data.COND_M_P2A.electrical_load,False,self.COND_HS_2A,self.COND_P_2A_Open,self.COND_P_2A_Closed)

    def OnRegister(self,world:SimulationContext) -> None:

        self.Atmosphere = Atmosphere()

        #Main Condenser
        self._data.COND_HX_9 = TankRect(20,10,20,3800000,True) #made up, 1 million gallons

        self._data.CondSuction = Pipe(1.22)

        self._data.CondensateSuctionHeader = Header(1.22,10,0,False,start_full=True)

        self._data.COND_M_P1A = ElectricalMotor(1780,4160,60,1250)
        self._data.COND_P_1A = Pump(693.992,1.103e+6,self._data.COND_M_P1A,0.914,shutoff_ratio=1.03)

        self._data.BoosterSuctionHeader = Header(0.914,10,0,False,start_full=True)

        self._data.COND_M_P2A = ElectricalMotor(1780,4160,60,3000)
        self._data.COND_P_2A = Pump(693.992,2757902.92,self._data.COND_M_P2A,0.762,shutoff_ratio=1.03)

        self._data.BoosterDischargeHeader = Header(0.762,10,0,False,start_full=True)

        world.SimulationStateRegistry.SetState("Condensate",self._data)
        
    def OnTick(self,world:SimulationContext,ctx:TickContext) -> None:
        delta = ctx.Delta

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")



        

        
        

        






