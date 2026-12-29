from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from server import devices
from simulation.device_types import Indicator, SBMSelector, AnnunciatorBoard, Pushbutton
from simulation.columbia.fluid import Pump, Valve, Pipe, TankRect, TankCylinder, Header, ElectricalMotor, Atmosphere, FluidRegistry
from simulation.columbia.electrical.electrical_ac import DHPBreaker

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

        self.P603_A7 = AnnunciatorBoard("P603_A7",["125VDCLOSS"])
        self.P603_ACK = Pushbutton("P603_ACK")
        self.P603_RESET = Pushbutton("P603_RESET")

        devices.REGISTRY.add_device(self.P603_A7)

    def OnSimulationStart(self, world):
        super().OnSimulationStart(world)
        Registry:FluidRegistry
        Registry = world.SimulationStateRegistry.GetState("Fluid").REGISTRY

        Registry.register(self.TestPump1,self.HighPointVent,self.TestPump1DischargeValve)

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")

        AcPower.Breakers["CRD-CB-1A"] = DHPBreaker(AcPower.Conductors["7"],self.TestMotor1.electrical_load,False,self.CRD_HS_P1A,self.CRD_P1A_OPEN,self.CRD_P1A_CLOSED)

    def OnRegister(self,world:SimulationContext) -> None:

        self.TestTank1 = TankCylinder(5, 7, 100000, True)
        self.TestTank2 = TankCylinder(5, 7, 100000, False)
        self.DischargeHeader = Header(0.0508, 5, 0, False)   # starts full of air
        self.HighPointVent = Valve(0.02, 0)
        self.Atmosphere = Atmosphere()
 
        self.DischargeHeader.connect_outlet(self.HighPointVent, 0.0508)
        self.HighPointVent.connect_output(self.Atmosphere)
 
        self.TestMotor1 = ElectricalMotor(1780,4160,60,250)
        self.TestPump1 = Pump(100, 6894757, self.TestMotor1, 0.0508)
        self.TestPump1Suction = Pipe(0.1016)
        self.TestPump1DischargeValve = Valve(0.0508, 0)
 
        self.TestTank1.connect_outlet(self.TestPump1Suction)
        self.TestPump1.connect_input(self.TestPump1Suction)
        self.DischargeHeader.connect_inlet(self.TestPump1)
        self.DischargeHeader.connect_outlet(self.TestPump1DischargeValve)
        self.TestTank2.connect_inlet(self.TestPump1DischargeValve, 7)
 
        self.header_full = False
        self.HighPointVent.set_percent_open(100)   # let the air out while filling

        world.SimulationStateRegistry.SetState("CRD",self._data)
        
    def OnTick(self,world:SimulationContext,ctx:TickContext) -> None:
        delta = ctx.Delta

        if self.HighPointVent.phase == "water":
            self.HighPointVent.set_percent_open(0)
            self.TestPump1DischargeValve.set_percent_open(100)
            print("wotor")

        print(round(self.TestTank1.get_level_m(),1),round(self.TestTank2.get_level_m(),1),round(self.TestPump1DischargeValve.flow_m3s*1000,1))
        

        """FluidRegistry = world.SimulationStateRegistry.GetState("Fluid").FLUID_REGISTRY

        #print(FluidRegistry.valves["CRD-FCV-2A"].get_flow_gpm(), " FCV Flow")
        #print(FluidRegistry.nodes["CRD_Discharge"].get_pressure_psig(), " CRD Discharge press")
        #print(FluidRegistry.nodes["CRD_Suction"].get_pressure_psig(), " CRD Suction press")
    

        if self.CRD_HS_P1A.get_field_by_id(0).value == 0:
            FluidRegistry.get_pump("CRD-P-1A").stop()
        elif self.CRD_HS_P1A.get_field_by_id(0).value  == 2:
            FluidRegistry.get_pump("CRD-P-1A").start()

        if FluidRegistry.get_pump("CRD-P-1A").running == True:
            self.P603_A7.set_signal_annunciator_by_string("125VDCLOSS",True)
        else:
            self.P603_A7.set_signal_annunciator_by_string("125VDCLOSS",False)

        if self.P603_ACK.get_field_by_id(0) == True and self.P603_ACK.Debounce == False:
            self.P603_A7.ack_all()
            self.P603_ACK.Debounce = True
        else:
            self.P603_ACK.Debounce = False

        if self.P603_RESET.get_field_by_id(0) == True and self.P603_RESET.Debounce == False:
            self.P603_A7.reset_all()
            self.P603_RESET.Debounce = True
        else:
            self.P603_RESET.Debounce = False

        if self.CRD_HS_V3.get_field_by_id(0).value  == 0:
            FluidRegistry.get_valve("CRD-V-3").stroke_shut(delta)
        elif self.CRD_HS_V3.get_field_by_id(0).value  == 2:
            FluidRegistry.get_valve("CRD-V-3").stroke_open(delta)

        self.CRD_P1A_CLOSED.set_field_value(0,FluidRegistry.get_pump("CRD-P-1A").running)
        self.CRD_P1A_OPEN.set_field_value(0,FluidRegistry.get_pump("CRD-P-1A").running==False)

        self.CRD_V3_CLOSED.set_field_value(0,FluidRegistry.get_valve("CRD-V-3").percent_open<100)
        self.CRD_V3_OPEN.set_field_value(0,FluidRegistry.get_valve("CRD-V-3").percent_open>0)"""

        
        

        






