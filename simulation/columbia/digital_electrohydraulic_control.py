from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from server import devices
from simulation.device_types import Indicator, SBMSelector, Pushbutton, Gauge, DeviceDEHHMI, SBMBreaker
from simulation.columbia.fluid import Pump, Valve, Pipe, TankRect, TankCylinder, Header, ElectricalMotor, AirOperator, HydraulicOperator, Atmosphere, FluidRegistry, BoilerTank, CheckValve, ReliefValve, Solenoid
from simulation.columbia.electrical.electrical_ac import DHPBreaker, MCCBucket
import time
from datetime import datetime
import numpy as np
import statistics
from enum import IntEnum

class Indicator(devices.DeviceBase):
    def __init__(self, name: str):
        super().__init__(device_type="Indicator",name=name)
        self._fields = [devices.DeviceField("Lit",0,False)]

class TriconAlarmLevel(IntEnum): #idk heres what ive got for now
    TRIP = 0
    FIRST_OUT = 1
    WARNING = 2
    TROUBLE = 3
    INFORMATION = 4
    EVENT = 5


class TriconAlarms(IntEnum):
    # NAME = tag, message, level
    TP_1_FAIL = "mALM_TP1_BAD", "THROTTLE PRESSURE INPUT 1 FAILED", TriconAlarmLevel.TROUBLE
    TP_2_FAIL = "mALM_TP2_BAD", "THROTTLE PRESSURE INPUT 2 FAILED", TriconAlarmLevel.TROUBLE
    TP_3_FAIL = "mALM_TP3_BAD", "THROTTLE PRESSURE INPUT 3 FAILED", TriconAlarmLevel.TROUBLE

    TP_IN_MANUAL = "mALM_TP_MANUAL", "THROTTLE PRESS CO IN MANUAL", TriconAlarmLevel.WARNING

    def __new__(cls, tag, comment, level):
        number = len(cls.__members__) + 1
        alarm = int.__new__(cls, number)
        alarm._value_ = number
        alarm.tag = tag
        alarm.comment = comment
        alarm.level = level
        return alarm

class PLCInput4_20mA:
    def __init__(self,scale_low:float,scale_high:float):
        self.scale_low = scale_low
        self.scale_high = scale_high
        self.value = 0
        self.bad = False

    def SetInput(self,input_raw):
        if input_raw < self.scale_low or input_raw > self.scale_high:
            self.bad = True
        else:
            self.bad = False

        self.value = input_raw


class DECLogic:
    alarms = {} #active alarms, and when each one came in

    latched = True

    speed_pickup_1 = 0
    speed_pickup_2 = 0
    speed_pickup_3 = 0
    speed_input_selector = 0
    speed = 0 #voted

    #speed control
    speed_rate = 200
    speed_target = 1800
    speed_demand = 0
    speed_hold = False

    #pressure
    throttle_press_1 = PLCInput4_20mA(-1,1400)
    throttle_press_2 = PLCInput4_20mA(-1,1400)
    throttle_press_3 = PLCInput4_20mA(-1,1400)
    pressure_input_selector = 0
    throttle_pressure = 0 #voted

    tp_1_bypass = False
    tp_2_bypass = False
    tp_3_bypass = False

    #pressure control
    pressure_rate = 50#psi/min
    pressure_target = 960
    pressure_demand = 960
    tp_demand_auto = 0
    tp_demand = 0
    tp_auto = True
    tp_ramp = False

    #bpv control
    bpv_target = 0
    bpv_demand = 0
    bpv_ramp = False
    bpv_fast_action = False
    bpv_auto = True

    opc_actuate = False #temporary?
    bpv_fast_open_arm = False

    def GenerateAlarm(self,message:str):
        time.get_clock_info('time')
        #TODO

    def SetAlarm(self,alarm:TriconAlarms,active:bool = True):
        newly_active = active and not alarm in self.alarms
        if newly_active:
            self.alarms[alarm] = datetime.now()
        elif not active:
            self.alarms.pop(alarm,None)
        #if newly_active:
            #self.GenerateAlarm(alarm.comment)

    def GetAlarms(self) -> list[dict]:
        """Everything about each active alarm, newest first."""
        newest_first = sorted(self.alarms.items(),key=lambda item: item[1],reverse=True)
        return [{
            "tag": alarm.tag,
            "comment": alarm.comment,
            "level": int(alarm.level),
            "date": came_in.strftime("%d/%m/%Y"),
            "time": came_in.strftime("%I:%M:%S %p"),
        } for alarm, came_in in newest_first]

    def Logic(self,delta):

        #Pressure input selector

        tp_1_ok = not (self.throttle_press_1.bad or self.tp_1_bypass == True)
        tp_2_ok = not (self.throttle_press_2.bad or self.tp_2_bypass == True)
        tp_3_ok = not (self.throttle_press_3.bad or self.tp_3_bypass == True)

        tp_signals = []
        if tp_1_ok:
            tp_signals.append(self.throttle_press_1.value)
        if tp_2_ok:
            tp_signals.append(self.throttle_press_2.value)
        if tp_3_ok:
            tp_signals.append(self.throttle_press_3.value)

        self.SetAlarm(TriconAlarms.TP_1_FAIL,self.throttle_press_1.bad)
        self.SetAlarm(TriconAlarms.TP_2_FAIL,self.throttle_press_2.bad)
        self.SetAlarm(TriconAlarms.TP_3_FAIL,self.throttle_press_3.bad)

        #TODO: bypass alarms

        if len(tp_signals) == 3:
            self.throttle_pressure = statistics.median(tp_signals)
        elif len(tp_signals) == 2:
            self.throttle_pressure = max(tp_signals)
        elif len(tp_signals) == 1:
            self.throttle_pressure = tp_signals[0]
        else:
            self.tp_auto = False

        self.SetAlarm(TriconAlarms.TP_IN_MANUAL,not self.tp_auto)

        #Pressure control

        #TP Demand setter (go = tp ramp = true, hold = tp ramp = false)
        if self.tp_ramp:
            if self.pressure_target != self.pressure_demand:
                setpoint_diff = self.pressure_target - self.pressure_demand

                self.pressure_demand += min(max(setpoint_diff,-self.pressure_rate * (delta/60)), self.pressure_rate * (delta/60))
            else:
                self.tp_ramp = False

        self.tp_demand_auto = min(max(self.throttle_pressure-self.pressure_demand,0),30)*3.33

        if self.tp_auto:
            self.tp_demand = self.tp_demand_auto

        #TODO: TP flow limiter
        #TODO: TP Manual

        if self.bpv_auto:
            self.bpv_demand = min(max((self.tp_demand-6.66) * 4,0),100) #2 PSI bias, x4 (at ~ 25% demand, BPV fully open)

        #TODO: 23" HG BP Bypass closure
        #TODO: BPV Manual



PA_PER_PSI = 6894.757

def psig(pascals):
    return pascals / PA_PER_PSI - 14.696

class SolenoidValve(Valve):
    """Valve worked directly by a solenoid. Call Update every tick."""
    def __init__(self, diameter: float, opens_energized: bool):
        super().__init__(diameter, 0 if opens_energized else 100)
        self.solenoid = Solenoid(480) #TODO: real power sources
        self.opens_energized = opens_energized

    def Update(self, demand: bool):
        self.solenoid.SetCoilDemand(demand)
        self.solenoid.update()
        self.set_percent_open(100 if self.solenoid.energized == self.opens_energized else 0)

class DECSystem(SimulationModule):
    def __init__(self):
        super().__init__()

        self.TURB_TRIP_1 = Pushbutton("TURB_TRIP_1") # we cannot push these at the same time, so i might have to make these do funky things
        self.TURB_TRIP_2 = Pushbutton("TURB_TRIP_2")

        self.DEH_HS_1A = SBMBreaker("DEH_P_1A",2,2)
        self.DEH_P_1A_Closed = Indicator("DEH_P_1A_Closed")
        self.DEH_P_1A_Open = Indicator("DEH_P_1A_Open")

        self.DEH_HS_1B = SBMBreaker("DEH_P_1B",2,2)
        self.DEH_P_1B_Closed = Indicator("DEH_P_1B_Closed")
        self.DEH_P_1B_Open = Indicator("DEH_P_1B_Open")

        devices.REGISTRY.add_device(self.TURB_TRIP_1)
        devices.REGISTRY.add_device(self.TURB_TRIP_2)

        devices.REGISTRY.add_device(self.DEH_HS_1A)
        devices.REGISTRY.add_device(self.DEH_P_1A_Closed)
        devices.REGISTRY.add_device(self.DEH_P_1A_Open)

        devices.REGISTRY.add_device(self.DEH_HS_1B)
        devices.REGISTRY.add_device(self.DEH_P_1B_Closed)
        devices.REGISTRY.add_device(self.DEH_P_1B_Open)

        self._data = SimulationModuleData()

    def OnSimulationStart(self, world):
        super().OnSimulationStart(world)
        Registry:FluidRegistry
        Registry = world.SimulationStateRegistry.GetState("Fluid").REGISTRY

        MainSteam = world.SimulationStateRegistry.GetState("MainSteam")

        MainSteam.MAINSTEAMHEADER.connect_outlet(self.MS_V_GV1)
        self.MS_V_GV1.connect_output(self.Atmosphere) #TODO: Turbine

        MainSteam.BypassManifoldBefore.connect_outlet(self.MS_V_160A)
        self.MS_V_160A.connect_output(self.Atmosphere) #TODO: Condenser

        MainSteam.BypassManifoldBefore.connect_outlet(self.MS_V_160B)
        self.MS_V_160B.connect_output(self.Atmosphere) #TODO: Condenser

        MainSteam.BypassManifoldBefore.connect_outlet(self.MS_V_160C)
        self.MS_V_160C.connect_output(self.Atmosphere) #TODO: Condenser

        MainSteam.BypassManifoldBefore.connect_outlet(self.MS_V_160D)
        self.MS_V_160D.connect_output(self.Atmosphere) #TODO: Condenser

        Registry.register(self.MS_V_GV1)
        Registry.register(self.MS_V_160A,self.MS_V_160B,self.MS_V_160C,self.MS_V_160D)

        self.ConnectHydraulics(Registry)

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")

        #TODO: real power sources (MC-1A and MC-2C), real overcurrent setpoints
        AcPower.Breakers["DEH-CB-1A"] = MCCBucket(AcPower.Conductors["71"],self._data.DEH_M_P1A.electrical_load,False,overload_setpoint=125,disconnect_trip_setpoint=1000)
        AcPower.Breakers["DEH-CB-1B"] = MCCBucket(AcPower.Conductors["81"],self._data.DEH_M_P1B.electrical_load,False,overload_setpoint=125,disconnect_trip_setpoint=1000)

        #each quadvoter path has one valve on each power source, so losing one source can't trip the turbine
        #TODO: real power sources (IN-1 and IN-5)
        for path in self._data.Quadvoter:
            for valve, bus in zip(path,("71","81")):
                valve.solenoid.connect(AcPower.Conductors[bus])
        for valve, bus in zip(self._data.OPCValves,("71","81")):
            valve.solenoid.connect(AcPower.Conductors[bus])
        for operator in self.BypassOperators:
            operator.reset_solenoid.connect(AcPower.Conductors["71"])

    def ConnectHydraulics(self,Registry:FluidRegistry):
        Data = self._data

        #reservoir vent
        Data.DEH_TK_2.connect_outlet(Data.DEH_DY_1,Data.DEH_TK_2.diameter)
        Data.DEH_DY_1.connect_output(self.Atmosphere)

        #reservoir -> pump -> check valve -> header
        for pump, check_valve in ((Data.DEH_P_1A,Data.DEH_V_19A),(Data.DEH_P_1B,Data.DEH_V_19B)):
            Data.DEH_TK_2.connect_outlet(pump)
            check_valve.connect_input(pump)
            Data.DEH_Hydraulic_Header.connect_inlet(check_valve)

        Data.DEH_Hydraulic_Header.connect_outlet(Data.DEH_RV_22)
        Data.DEH_TK_2.connect_inlet(Data.DEH_RV_22,Data.DEH_TK_2.diameter)

        Data.DEH_Hydraulic_Header.connect_outlet(self.AccumulatorPiston)
        Data.DEH_Accumulators.connect_inlet(self.AccumulatorPiston)

        #the governor and bypass valve operators feed the GV trip header, and that feeds the TV one
        Data.ETS_GV_Header.connect_outlet(Data.DEH_V_1)
        Data.ETS_TV_Header.connect_inlet(Data.DEH_V_1)

        #trips: the quadvoter dumps the TV header (and the GV header through DEH-V-1), OPC only the GV header
        for first, second in Data.Quadvoter:
            Data.ETS_TV_Header.connect_outlet(first)
            second.connect_input(first)
            Data.DEH_TK_2.connect_inlet(second,Data.DEH_TK_2.diameter)
            Registry.register(second)
        for valve in Data.OPCValves:
            Data.ETS_GV_Header.connect_outlet(valve)
            Data.DEH_TK_2.connect_inlet(valve,Data.DEH_TK_2.diameter)
            Registry.register(valve)

        Registry.register(Data.DEH_DY_1,Data.DEH_V_19A,Data.DEH_V_19B,Data.DEH_RV_22,self.AccumulatorPiston,Data.DEH_V_1)

    def UpdateHydraulics(self,world:SimulationContext):
        Data = self._data

        pressure = psig(Data.DEH_Hydraulic_Header.pressure)
        Data.DEH_Pressure = pressure

        #the pistons bottom out when the accumulators are empty, so the nitrogen stays in
        has_fluid = Data.DEH_Accumulators.mass > 10
        filling = Data.DEH_Hydraulic_Header.pressure > Data.DEH_Accumulators.pressure
        self.AccumulatorPiston.set_percent_open(100 if has_fluid or filling else 0)

        for path in Data.Quadvoter:
            for valve in path:
                valve.Update(Data.DEC_Logic.latched) #energized shut
        for valve in Data.OPCValves:
            valve.Update(Data.DEC_Logic.opc_actuate) #energized open
        for operator in self.BypassOperators:
            operator.reset_solenoid.SetCoilDemand(not Data.DEC_Logic.bpv_fast_open_arm)

    def OnRegister(self,world:SimulationContext) -> None:

        self.Atmosphere = Atmosphere()

        #TODO: real pipe sizes
        Data = self._data
        Data.DEH_DY_1 = Pipe(0.1) #reservoir vent to atmosphere
        Data.DEH_TK_2 = Header(0.8,1.9,750,False) #250 gal

        #50 HP, 35 gpm. Variable displacement pumps hold about 2100 psig at any normal flow
        Data.DEH_M_P1A = ElectricalMotor(1780,480,60,50)
        Data.DEH_M_P1B = ElectricalMotor(1780,480,60,50)
        Data.DEH_P_1A = Pump(2.208,2050*PA_PER_PSI,Data.DEH_M_P1A,shutoff_ratio=1.02)
        Data.DEH_P_1B = Pump(2.208,2050*PA_PER_PSI,Data.DEH_M_P1B,shutoff_ratio=1.02)
        Data.DEH_P_1A.efficiency = Data.DEH_P_1B.efficiency = 0.88
        Data.DEH_V_19A = CheckValve(0.05)
        Data.DEH_V_19B = CheckValve(0.05)
        Data.DEH_RV_22 = ReliefValve(0.01,2350*PA_PER_PSI)

        Data.DEH_Hydraulic_Header = Header(0.1524,10,0,False,start_full=True)

        #six 12.5 gal accumulators with a 1300 psig nitrogen charge, as one tank
        Data.DEH_Accumulators = TankCylinder(0.5,1.446,0,False)
        Data.DEH_Accumulators.set_pressure(101325 + 1300*PA_PER_PSI)
        self.AccumulatorPiston = Valve(0.05,0)

        #emergency trip headers. TV is for throttle and reheat stop valves, GV for governor, intercept and bypass valves
        Data.ETS_TV_Header = Header(0.05,10,0,False,start_full=True)
        Data.ETS_GV_Header = Header(0.05,10,0,False,start_full=True)
        Data.DEH_V_1 = CheckValve(0.025)

        #two paths of two valves in series
        Data.Quadvoter = [[SolenoidValve(0.05,False) for _ in range(2)] for _ in range(2)]
        Data.OPCValves = [SolenoidValve(0.05,True) for _ in range(2)] #either one dumps the GV header

        Data.DEH_Pressure = 0.0          #psig
        self.hydraulics_up = False

        #turbine governor valves
        #TODO: throttle valves (on ETS_TV_Header), and the other three governor valves
        self.MS_V_GV1_Operator = HydraulicOperator([],Data.DEH_Hydraulic_Header,stroke_seconds=2,fail_seconds=2,
                                                   trip_header=Data.ETS_GV_Header,drain=Data.DEH_TK_2,cylinder_litres=1)
        self.MS_V_GV1 = Valve(0.7112,0,self.MS_V_GV1_Operator)

        #bypass valves, which open fast on a trip when armed
        #TODO: real stroke times
        self.BypassOperators = [HydraulicOperator([],Data.DEH_Hydraulic_Header,stroke_seconds=2,fail_seconds=2,
                                                  trip_header=Data.ETS_GV_Header,drain=Data.DEH_TK_2,cylinder_litres=1,
                                                  trip_opens=True,reset_solenoid=Solenoid(480),servo_seconds=0.7) for _ in range(4)]
        (self.MS_V_160A_Operator,self.MS_V_160B_Operator,
         self.MS_V_160C_Operator,self.MS_V_160D_Operator) = self.BypassOperators
        self.MS_V_160A = Valve(0.2032,0,self.MS_V_160A_Operator)
        self.MS_V_160B = Valve(0.2032,0,self.MS_V_160B_Operator)
        self.MS_V_160C = Valve(0.2032,0,self.MS_V_160C_Operator)
        self.MS_V_160D = Valve(0.2032,0,self.MS_V_160D_Operator)

        self._data.DEC_Logic = DECLogic()

        self.DEH_HMI = DeviceDEHHMI("DEH_HMI")
        devices.REGISTRY.add_device(self.DEH_HMI)

        world.SimulationStateRegistry.SetState("DEC",self._data)
        
    def OnTick(self,world:SimulationContext,ctx:TickContext) -> None:
        delta = ctx.Delta

        MainSteam = world.SimulationStateRegistry.GetState("MainSteam")

        Data = self._data

        DEC_Logic:DECLogic
        DEC_Logic = self._data.DEC_Logic

        DEC_Logic.throttle_press_1.SetInput((MainSteam.MAINSTEAMHEADER.pressure/6895) - 14.7)
        DEC_Logic.throttle_press_2.SetInput((MainSteam.MAINSTEAMHEADER.pressure/6895) - 14.7)
        DEC_Logic.throttle_press_3.SetInput((MainSteam.MAINSTEAMHEADER.pressure/6895) - 14.7)

        AcPower = world.SimulationStateRegistry.GetState("ElectricalAC")


        if self.DEH_HS_1A.get_field_by_id(0).value <= 1:
            AcPower.Breakers["DEH-CB-1A"].SetCoilDemand(False)
        elif self.DEH_HS_1A.get_field_by_id(0).value == 2:
            #dont know yet
            pass
        elif self.DEH_HS_1A.get_field_by_id(0).value == 3:
            AcPower.Breakers["DEH-CB-1A"].SetCoilDemand(True)

        if self.DEH_HS_1B.get_field_by_id(0).value <= 1:
            AcPower.Breakers["DEH-CB-1B"].SetCoilDemand(False)
        elif self.DEH_HS_1B.get_field_by_id(0).value == 2:
            #dont know yet
            pass
        elif self.DEH_HS_1B.get_field_by_id(0).value == 3:
            AcPower.Breakers["DEH-CB-1B"].SetCoilDemand(True)

        if self.TURB_TRIP_1.get_field_by_id(0).value == True or self.TURB_TRIP_2.get_field_by_id(0).value == True:
            DEC_Logic.latched = False

        self.DEH_P_1A_Closed.set_field_value(0,AcPower.Breakers["DEH-CB-1A"].ClosedIndicator())
        self.DEH_P_1A_Open.set_field_value(0,AcPower.Breakers["DEH-CB-1A"].OpenIndicator())

        self.DEH_P_1B_Closed.set_field_value(0,AcPower.Breakers["DEH-CB-1B"].ClosedIndicator())
        self.DEH_P_1B_Open.set_field_value(0,AcPower.Breakers["DEH-CB-1B"].OpenIndicator())

        DEC_Logic.Logic(delta)

        self.UpdateHydraulics(world)

        self.MS_V_160A_Operator.demand = DEC_Logic.bpv_demand
        self.MS_V_160B_Operator.demand = DEC_Logic.bpv_demand
        self.MS_V_160C_Operator.demand = DEC_Logic.bpv_demand
        self.MS_V_160D_Operator.demand = DEC_Logic.bpv_demand

        #DEH Display updates

        self.DEH_HMI.update(DEC_Logic.pressure_demand,
                            DEC_Logic.throttle_pressure,
                            0,
                            0,
                            [self.MS_V_160A.get_percent_open(),self.MS_V_160B.get_percent_open(),self.MS_V_160C.get_percent_open(),self.MS_V_160D.get_percent_open()],
                            [0,0,0,0],
                            [0,0,0,0],
                            "REACTOR STARTUP",
                            DEC_Logic.GetAlarms(),
                            datetime.now().strftime("%I:%M:%S %p"),
                            datetime.now().strftime("%d/%m/%Y")
        )



    


        
        

        






