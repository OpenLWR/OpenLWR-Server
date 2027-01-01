from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from server import devices
from simulation.device_types import Indicator, SBMSelector, AnnunciatorBoard, Pushbutton, Gauge
from simulation.columbia.fluid import Pump, Valve, Pipe, TankRect, TankCylinder, Header, ElectricalMotor, DoubleActingAirOperator, Solenoid, Atmosphere, FluidRegistry, CheckValve
from simulation.columbia.electrical.electrical_ac import DHPBreaker, MCCBucket
import numpy as np

class Indicator(devices.DeviceBase):
    def __init__(self, name: str):
        super().__init__(device_type="Indicator",name=name)
        self._fields = [devices.DeviceField("Lit",0,False)]


class PID:
    """The output and the integral are both kept within the limits. The integral also holds
    while the output is at a limit, so it doesn't wind up during a long error."""
    def __init__(self, kp: float, ki: float = 0, kd: float = 0, low: float = 0, high: float = 100):
        self.kp, self.ki, self.kd = kp, ki, kd
        self.low, self.high = low, high
        self.integral = 0
        self.last_value = None
        self.output = 0

    def Update(self, setpoint: float, value: float, delta: float) -> float:
        error = setpoint - value
        #on the value rather than the error, so a setpoint change doesn't kick it
        rate = 0 if self.last_value is None else (value - self.last_value) / delta
        self.last_value = value

        step = self.ki * error * delta
        output = self.kp * error + self.integral - self.kd * rate
        if (output < self.high or step < 0) and (output > self.low or step > 0):
            self.integral = min(max(self.integral + step, self.low), self.high)

        self.output = min(max(self.kp * error + self.integral - self.kd * rate, self.low), self.high)
        return self.output


class FWLC(SimulationModule):
    def __init__(self):
        super().__init__()

        self._data = SimulationModuleData()

    def OnSimulationStart(self, world):
        super().OnSimulationStart(world)
        Registry:FluidRegistry
        Registry = world.SimulationStateRegistry.GetState("Fluid").REGISTRY

        Condensate = world.SimulationStateRegistry.GetState("Condensate")
        CRD = world.SimulationStateRegistry.GetState("CRD")
        CAS = world.SimulationStateRegistry.GetState("CAS")
        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")

        #TODO: feed pumps and heaters. For now this comes straight off the booster pumps
        Condensate.BoosterDischargeHeader.connect_outlet(self._data.RFW_FCV_10A)
        CRD.RPV.connect_inlet(self._data.RFW_FCV_10A)
        Registry.register(self._data.RFW_FCV_10A)

        self._data.RFW_AO_FCV10A.supply = CAS.CAS_MAIN_HEADER
        #TODO: real power source
        self._data.RFW_AO_FCV10A.open_solenoid.connect(AcPower.Conductors["71"])
        self._data.RFW_AO_FCV10A.close_solenoid.connect(AcPower.Conductors["71"])

    def OnRegister(self,world:SimulationContext) -> None:

        self.Atmosphere = Atmosphere()

        #16" valve, but the trim only passes about 25% feed flow, so the diameter is the trim's
        self._data.RFW_AO_FCV10A = DoubleActingAirOperator(Solenoid(480),Solenoid(480),stroke_seconds=20)
        self._data.RFW_FCV_10A = CheckValve(0.11,0,self._data.RFW_AO_FCV10A) #TODO: this is temporarily check valve to prevent backflow

        #startup level controller, single element
        self._data.RFW_LIC_620 = PID(kp=5,ki=0.03)
        self._data.RFW_LIC_620_Setpoint = 36 #inches

        world.SimulationStateRegistry.SetState("FWLC",self._data)
        
    def OnTick(self,world:SimulationContext,ctx:TickContext) -> None:
        delta = ctx.Delta

        level = world.SimulationStateRegistry.GetState("CRD").RPV.get_level_m()*39.3701 - 527.5
        demand = self._data.RFW_LIC_620.Update(self._data.RFW_LIC_620_Setpoint,level,delta)

        #positioner, holds within 1% of demand
        position = self._data.RFW_FCV_10A.get_percent_open()
        self._data.RFW_AO_FCV10A.open_solenoid.SetCoilDemand(position < demand - 1 or (demand >= 100 and position < 100))
        self._data.RFW_AO_FCV10A.close_solenoid.SetCoilDemand(position > demand + 1 or (demand <= 0 and position > 0))

        
        

        






