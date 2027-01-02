from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from server import devices
from simulation.device_types import Indicator, SBMSelector, AnnunciatorBoard, Pushbutton, Gauge
from simulation.columbia.fluid import Pump, Valve, Pipe, TankRect, TankCylinder, Header, ElectricalMotor, AirOperator, Solenoid, Atmosphere, FluidRegistry, BoilerTank
from simulation.columbia.electrical.electrical_ac import DHPBreaker, MCCBucket
import numpy as np

class Indicator(devices.DeviceBase):
    def __init__(self, name: str):
        super().__init__(device_type="Indicator",name=name)
        self._fields = [devices.DeviceField("Lit",0,False)]


class MainSteam(SimulationModule):
    def __init__(self):
        super().__init__()

        self._data = SimulationModuleData()

        self.MS_HS_146 = SBMSelector("MS_V_146",1)
        self.MS_V_146_OPEN = Indicator("MS_V_146_OPEN")
        self.MS_V_146_CLOSED = Indicator("MS_V_146_CLOSED")
        devices.REGISTRY.add_device(self.MS_HS_146)
        devices.REGISTRY.add_device(self.MS_V_146_OPEN)
        devices.REGISTRY.add_device(self.MS_V_146_CLOSED)        

        self.MS_HS_22A = SBMSelector("MS_V_22A",1)
        self.MS_V_22A_OPEN = Indicator("MS_V_22A_OPEN")
        self.MS_V_22A_CLOSED = Indicator("MS_V_22A_CLOSED")
        devices.REGISTRY.add_device(self.MS_HS_22A)
        devices.REGISTRY.add_device(self.MS_V_22A_OPEN)
        devices.REGISTRY.add_device(self.MS_V_22A_CLOSED)

        self.MS_HS_28A = SBMSelector("MS_V_28A",1)
        self.MS_V_28A_OPEN = Indicator("MS_V_28A_OPEN")
        self.MS_V_28A_CLOSED = Indicator("MS_V_28A_CLOSED")
        devices.REGISTRY.add_device(self.MS_HS_28A)
        devices.REGISTRY.add_device(self.MS_V_28A_OPEN)
        devices.REGISTRY.add_device(self.MS_V_28A_CLOSED)

    def OnSimulationStart(self, world):
        super().OnSimulationStart(world)
        Registry:FluidRegistry
        Registry = world.SimulationStateRegistry.GetState("Fluid").REGISTRY

        world.SimulationStateRegistry.GetState("CRD").RPV.connect_outlet(self._data.MSLA,16.4592) # 648"
        self._data.MS_V_22A.connect_input(self._data.MSLA)
        self._data.MS_V_28A.connect_input(self._data.MS_V_22A)
        self._data.MAINSTEAMHEADER.connect_inlet(self._data.MS_V_28A)

        self._data.MAINSTEAMHEADER.connect_outlet(self._data.MS_V_146)
        self._data.MS_V_146.connect_output(self._data.BypassManifoldBefore)

        Registry.register(self._data.MS_V_28A)
        Registry.register(self._data.MS_V_146)

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")

        CAS = world.SimulationStateRegistry.GetState("CAS")

        self._data.MS_V_28A_Operator.supply = CAS.CAS_MAIN_HEADER
        
        #TODO: real power source, real overcurrent setpoints
        AcPower.Breakers["MS-MO-146"] = MCCBucket(AcPower.Conductors["71"],self._data.MS_V_146_Operator.electrical_load,False,overload_setpoint=2.5,disconnect_trip_setpoint=20)

        #each MSIV has two solenoids on separate buses, and closes when both lose power
        #TODO: real RPS buses (120V)
        for operator in (self._data.MS_V_22A_Operator,self._data.MS_V_28A_Operator):
            for bus, solenoid in zip(("71","81"),operator.solenoids):
                solenoid.connect(AcPower.Conductors[bus])
                solenoid.SetCoilDemand(True)


    def OnRegister(self,world:SimulationContext) -> None:

        self.Atmosphere = Atmosphere()

        self._data.MSLA = Pipe(0.6604) #26"
        self._data.MS_V_22A_Operator = AirOperator([Solenoid(480),Solenoid(480)],stroke_seconds=4,fail_seconds=4,rated_pressure_pa=551581,spring_start_pa=482633,spring_end_pa=537791) #closed at 70 psig, open at 78
        self._data.MS_V_28A_Operator = AirOperator([Solenoid(480),Solenoid(480)],stroke_seconds=4,fail_seconds=4,rated_pressure_pa=551581,spring_start_pa=482633,spring_end_pa=537791) #closed at 70 psig, open at 78
        self._data.MS_V_22A = Valve(0.6604,100,self._data.MS_V_22A_Operator)
        self._data.MS_V_28A = Valve(0.6604,100,self._data.MS_V_28A_Operator)

        self._data.MAINSTEAMHEADER = Header(0.762,10,0,False)

        self._data.BypassManifoldBefore = Header(0.2032,5,0,False)

        self._data.MS_V_146_Operator = ElectricalMotor(1780,480,60,1.5)
        self._data.MS_V_146 = Valve(0.6096,100,self._data.MS_V_146_Operator,18000)

        world.SimulationStateRegistry.SetState("MainSteam",self._data)
        
    def OnTick(self,world:SimulationContext,ctx:TickContext) -> None:
        delta = ctx.Delta

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")

        if self.MS_HS_146.get_field_by_id(0).value == 0:
            self.MS_V_146.direction = -1
            AcPower.Breakers["MS-MO-146"].SetCoilDemand(True)
        elif self.MS_HS_146.get_field_by_id(0).value == 2:
            self.MS_V_146.direction = 1
            AcPower.Breakers["MS-MO-146"].SetCoilDemand(True)
        else:
            AcPower.Breakers["MS-MO-146"].SetCoilDemand(False)

        #middle position leaves the solenoids as they are
        for operator, switch in ((self._data.MS_V_22A_Operator,self.MS_HS_22A),(self._data.MS_V_28A_Operator,self.MS_HS_28A)):
            position = switch.get_field_by_id(0).value
            for solenoid in operator.solenoids:
                solenoid.SetCoilDemand(position >= 1)

        self.MS_V_146_CLOSED.set_field_value(0,self._data.MS_V_146.get_percent_open()<100)
        self.MS_V_146_OPEN.set_field_value(0,self._data.MS_V_146.get_percent_open()>0)

        self.MS_V_22A_CLOSED.set_field_value(0,self._data.MS_V_22A.get_percent_open()<100)
        self.MS_V_22A_OPEN.set_field_value(0,self._data.MS_V_22A.get_percent_open()>0)

        self.MS_V_28A_CLOSED.set_field_value(0,self._data.MS_V_28A.get_percent_open()<100)
        self.MS_V_28A_OPEN.set_field_value(0,self._data.MS_V_28A.get_percent_open()>0)

        
        

        






