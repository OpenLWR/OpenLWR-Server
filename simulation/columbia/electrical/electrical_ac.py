from collections import deque
from server.simulation import simulation
from server import devices
from simulation.device_types import Indicator, SBMBreaker, SBMSelector, Gauge
import typing
import numpy as np


class ElectricalLoad:
    def __init__(self, load_watts: float = 0.0, voltage: float = 0.0,
                 power_factor: float = 1.0, frequency: float = 0.0):
        self._load_watts: float = load_watts
        self._voltage: float = voltage
        self._power_factor: float = power_factor
        self._frequency: float = frequency

    def GetRealPower(self) -> float:
        return self._load_watts

    def GetApparentPower(self) -> float:
        pf = self._power_factor if self._power_factor > 0 else 1.0
        return self._load_watts / pf

    def GetVoltage(self) -> float:
        return self._voltage

    def GetFrequency(self) -> float:
        return self._frequency

    def SetDemand(self, load_watts: float, power_factor: float):
        self._load_watts = load_watts
        self._power_factor = power_factor


class ElectricalConductor:
    def __init__(self, voltage: float = 0.0, resistance: float = 1.0, phase: float = 0.0, phases: int = 1):
        self._voltage: float = voltage
        self._current_amps: float = 0.0
        self._previous_amps:float = 0.0
        self._resistance: float = resistance
        self._frequency: float = 60.0
        self._phase: float = phase
        self._phases: int = phases
        self._direct_loads: list[ElectricalLoad] = []
        self._tick_loads: set[ElectricalLoad] = set()
        self._conductors: list[typing.Self] = []
        self._source: typing.Self | None = None
        self._feeders: set[typing.Self] = set()
        self._connectedBreakers: list["Breaker"] = []
        

    def ResetState(self) -> None:
        self._source = None
        self._feeders.clear()
        self._tick_loads.clear()
        self._voltage = 0.0
        self._frequency = 0.0
        self._phase = 0.0
        self._previous_amps = self._current_amps
        self._current_amps = 0.0

    def AddDirectLoad(self, load: ElectricalLoad) -> None:
        if load not in self._direct_loads:
            self._direct_loads.append(load)

    def AddTickLoad(self, load: ElectricalLoad) -> None:
        self._tick_loads.add(load)

    def GetAllLoads(self) -> set[ElectricalLoad]:
        return set(self._direct_loads) | self._tick_loads

    def GetRealPower(self) -> float:
        return sum(load.GetRealPower() for load in self.GetAllLoads())

    def GetApparentPower(self) -> float:
        return sum(load.GetApparentPower() for load in self.GetAllLoads())

    def GetReactivePower(self) -> float:
        apparent = self.GetApparentPower()
        real = self.GetRealPower()
        return max(0.0, apparent ** 2 - real ** 2) ** 0.5

    def GetPower(self) -> float:
        return self.GetApparentPower()

    def GetCurrent(self) -> float:
        return self._current_amps

    def CalculateCurrent(self, load_scale: float = 1.0) -> float:
        if not self._feeders or self._voltage <= 0:
            self._current_amps = 0.0
            return self._current_amps

        apparent_va = self.GetApparentPower() * load_scale
        if self._phases == 3:
            self._current_amps = apparent_va / (1.7320508075688772 * self._voltage)
        else:
            self._current_amps = apparent_va / self._voltage
        return self._current_amps

    def GetVoltage(self) -> float:
        return self._voltage

    def GetLoads(self) -> list[ElectricalLoad]:
        return list(self.GetAllLoads())

    def GetEnergizedBy(self) -> typing.Self | None:
        return self._source

    def AddLoad(self, load: ElectricalLoad) -> None:
        self.AddDirectLoad(load)

    def AddConductor(self, conductor: typing.Self) -> None:
        if conductor not in self._conductors:
            self._conductors.append(conductor)

    def GetPhase(self,delta:float = 0.0) -> float:
        return self._phase


class Source(ElectricalConductor):
    def __init__(self, voltage: float = 0.0, resistance:float = 1.0, phase: float = 0.0, phases: int = 1):
        super().__init__(voltage=voltage, resistance=resistance, phase=phase, phases=phases)

    def ResetState(self) -> None: #Override to allow something else to set voltage/frequency/etc
        self._source = None
        self._feeders.clear()
        self._tick_loads.clear()
        self._current_amps = 0.0

    def GetPhase(self,delta:float = 0.0) -> float: #Override GetPhase to generate the phase angle based on the frequency
        return (self._phase + self._frequency * 360.0 * delta) % 360.0


class Bus(ElectricalConductor):
    def __init__(self, voltage: float = 0.0, resistance:float = 1.0, phase: float = 0.0, phases: int = 1):
            super().__init__(voltage=voltage, resistance=resistance, phase=phase, phases=phases)

class Transformer(ElectricalConductor):
    def __init__(self, voltage: float = 0.0, resistance:float = 1.0, phase: float = 0.0, phases: int = 1, ratio: float = 1.0 ):
        super().__init__(voltage=voltage, resistance=resistance, phase=phase, phases=phases)
        self._ratio:float = ratio

    def GetVoltage(self): #returns secondary voltage, self._voltage is primary voltage 
        return self._ratio*self._voltage


# A line and load side is defined but power can flow either way
class Breaker:
    def __init__(
        self,
        line_side: ElectricalConductor | typing.Self | None = None,
        load_side: ElectricalConductor | ElectricalLoad | typing.Self | None = None,
        closed: bool = False,
    ):
        self._closed: bool = closed
        self._line_side = line_side
        self._load_side = load_side
        self._current_amps: float = 0.0

    def IsClosed(self) -> bool:
        return self._closed

    def GetCurrent(self) -> float:
        """Returns the current through the breaker in amps"""
        return self._current_amps

    def GetSeries(self) -> list["Breaker"]:
        """Returns all breakers in this series chain, ordered line side to load side"""
        breaker = self
        while breaker.IsLineSideBreaker():
            breaker = breaker._line_side

        chain = [breaker]
        while breaker.IsLoadSideBreaker():
            breaker = breaker._load_side
            chain.append(breaker)
        return chain

    def GetConnections(self):
        breaker = self

        while True:
            if breaker.IsLoadSideBreaker():
                breaker = breaker._load_side
            else:
                load = breaker._load_side
                break

        while True:
            if breaker.IsLineSideBreaker():
                breaker = breaker._line_side
            else:
                return breaker._line_side, load

    def IsAllClosed(self) -> bool:
        """Returns true if all breakers in series are closed"""
        breaker = self

        while True:
            if breaker.IsLineSideBreaker():
                breaker = breaker._line_side
            else:
                break

        while True:
            if not breaker.IsClosed():
                return False

            if breaker.IsLoadSideBreaker():
                breaker = breaker._load_side
            else:
                break

        return True

    def IsLineSideConductor(self) -> bool:
        """Returns true if line side of breaker is a conductor"""
        return isinstance(self._line_side, ElectricalConductor)

    def IsLineSideBreaker(self) -> bool:
        """Returns true if line side of breaker is a breaker"""
        return isinstance(self._line_side, Breaker)

    def IsLoadSideConductor(self) -> bool:
        """Returns true if load side of breaker is a conductor"""
        return isinstance(self._load_side, ElectricalConductor)

    def IsLoadSideBreaker(self) -> bool:
        """Returns true if load side of breaker is a breaker"""
        return isinstance(self._load_side, Breaker)

    def IsLoadSideLoad(self) -> bool:
        """Returns true if load side of breaker is a load"""
        return isinstance(self._load_side, ElectricalLoad)

    def Auxiliary(self,delta:float): #Is executed every tick
        pass

class Contactor(Breaker):
    def __init__(self, line_side=None, load_side=None, closed: bool = False, control_voltage_rating:float = 480):
        super().__init__(line_side=line_side, load_side=load_side, closed=closed)
        self._control_power_voltage = control_voltage_rating
        self._control_power_undervoltage = control_voltage_rating*0.85
        self._energize_coil = False

    def SetCoilDemand(self,demand:bool):
        self._energize_coil = demand

    def Auxiliary(self,_delta:float):
        if self._energize_coil and self._control_power_voltage > self._control_power_undervoltage:
            self._closed = True
        else:
            self._closed = False

class MCCBucket(Contactor):
    def __init__(self, line_side=None, load_side=None, closed: bool = False, control_voltage_rating:float = 120, control_voltage_source:ElectricalConductor|None = None, overload_setpoint:float = 25, overload_trip_class:int = 10, disconnect_trip_setpoint:float = 220):
            super().__init__(line_side=line_side, load_side=load_side, closed=closed)
            self._control_power_voltage = control_voltage_rating
            self._control_power_undervoltage = control_voltage_rating*0.85
            self._energize_coil = False

            self._disconnect_closed = True
            self._disconnect_tripped = False
            self._disconnect_trip_setpoint = disconnect_trip_setpoint #usually 8-11x motor FLA


            self._overload_tripped = False
            self._overload_setpoint = overload_setpoint #if 0 then no overload present, this value is usually 125% of FLA
            self._overload_trip_class = overload_trip_class

            self._control_voltage_source = control_voltage_source

            self._thermal = 0

    def CalculateOverload(self,delta:float):
        Current = self.GetCurrent()

        if Current > self._overload_setpoint*1.15:
            multiple = Current / self._overload_setpoint
            trip_time = self._overload_trip_class * ((6 / multiple) ** 2)

            self._thermal += delta / trip_time
        else:
            self._thermal = max(0, self._thermal - (delta / 60))

        if self._thermal >= 1:
            self._overload_tripped = True
            print("OL trip")

    def OpenDisconnect(self):
        if self._disconnect_closed == True or (self._disconnect_closed == False and self._disconnect_tripped):
            self._disconnect_closed = False
            self._disconnect_tripped = False

    def TripDisconnect(self):
        if self._disconnect_closed and self._disconnect_tripped == False:
            self._disconnect_closed = False
            self._disconnect_tripped = True

    def CloseDisconnect(self):
        if self._disconnect_closed == False and self._disconnect_tripped == False:
            self._disconnect_closed = True

    def ClosedIndicator(self) -> bool:
        if self._closed and self._control_power_voltage > self._control_power_undervoltage:
            return True

        return False

    def OpenIndicator(self) -> bool:
        if self._closed == False and self._control_power_voltage > self._control_power_undervoltage:
            return True
    
        return False
    
    def Auxiliary(self,delta:float):
        self._voltage_before_contactor = self._line_side.GetVoltage() if self._disconnect_closed else 0

        if self._control_voltage_source == None:
            #voltage source is from transformer in bucket
            #TODO: different way instead of assuming 480v?
            self._control_power_voltage = self._voltage_before_contactor/4
        else:
            self._control_power_voltage = self._control_voltage_source.GetVoltage()

        if self._overload_setpoint != 0:
            self.CalculateOverload(delta)

        if self.GetCurrent() > self._disconnect_trip_setpoint:
            print("fault trip")
            self.TripDisconnect()

        if self._energize_coil and self._control_power_voltage > self._control_power_undervoltage and self._overload_tripped == False and self._disconnect_closed:
            self._closed = True
        else:
            self._closed = False

class DHPBreaker(Breaker):
    def __init__(self, line_side=None, load_side=None, closed: bool = False, control_switch:SBMBreaker|SBMSelector = None, lamp_open:Indicator = None, lamp_closed:Indicator = None):
        super().__init__(line_side=line_side, load_side=load_side, closed=closed)
        self._control_power_voltage_close = 120
        self._control_power_voltage_trip = 120
        self._control_power_undervoltage = 105

        self._charged = False
        self._charging_time_length = 5 # seconds
        self._charging_time = -1

        self._anti_pump = False #switch in CLOSE while the breaker is not ready to close
        self._control_switch = control_switch
        self._lamp_open = lamp_open
        self._lamp_closed = lamp_closed

        self._trip_coil_failure = False

    def CloseElectrically(self):
        if self._control_power_voltage_close > self._control_power_undervoltage and self._charged == True and self._closed == False:
            self._closed = True
            self._charged = False

    def TripElectrically(self):
        if self._control_power_voltage_trip > self._control_power_undervoltage and self._closed == True and self._trip_coil_failure == False:
            self._closed = False

    def CreateControls(self,name:str):
        #Create typical switches and indicators
        switch = SBMBreaker(name,2,2)
        devices.REGISTRY.add_device(switch)
        self._control_switch = switch
        lc = Indicator(name+"Closed")
        devices.REGISTRY.add_device(lc)
        self._lamp_closed = lc
        lo = Indicator(name+"Open")
        devices.REGISTRY.add_device(lo)
        self._lamp_open = lo

    def Auxiliary(self,delta:float):
        if self._control_power_voltage_close > self._control_power_undervoltage and self._closed == False and self._charged == False:
            if self._charging_time == -1:
                self._charging_time = self._charging_time_length - delta
            elif self._charging_time > 0:
                self._charging_time -= delta
            else:
                self._charging_time = -1
                self._charged = True

        PTLPosition = 0
        TripPosition = 1
        ClosePosition = 3

        if self._control_switch != None:
            if self._control_switch.device_type == "SBMSelector":
                PTLPosition = -15
                TripPosition = 0
                ClosePosition = 2

            if self._control_switch.get_field_by_id(0).value == PTLPosition:
                self.TripElectrically() #Pull to lock

            if self._control_switch.get_field_by_id(0).value == TripPosition:
                self.TripElectrically()

            if self._control_switch.get_field_by_id(0).value == ClosePosition:
                if self._charged == False or self._closed == True:
                    self._anti_pump = True

                if self._anti_pump == False:
                    self.CloseElectrically()
            else:
                self._anti_pump = False

        if self._lamp_open != None:
            self._lamp_open.set_field_value(0,self._closed == False and self._control_power_voltage_trip > self._control_power_undervoltage)

        if self._lamp_closed != None:
            self._lamp_closed.set_field_value(0,self._closed == True and self._control_power_voltage_trip > self._control_power_undervoltage and self._trip_coil_failure == False) #closed lamp acts as indicator to health of trip coil

class Connection(Breaker):
    """Permenant connection"""
    def __init__(self, line_side=None, load_side=None):
        super().__init__(line_side=line_side, load_side=load_side, closed=True)

    def IsClosed(self) -> bool:
        return True

class ElectricalSystem(simulation.SimulationModule):
    def __init__(self):
        super().__init__()
        self._data = simulation.SimulationModuleData()
        self.Conductors: dict[str, ElectricalConductor] = {}
        self.Breakers: dict[str, Breaker] = {}

        self.Conductors["ashe250"] = Source(4160,0.0040)
        self.Conductors["1"] = Bus(4160,0.0040)
        self.Conductors["2"] = Bus(4160,0.0040)
        self.Conductors["3"] = Bus(4160,0.0040)

        self.Conductors["dg1"] = Source(4160,0)
        self.Conductors["7"] = Bus(4160)

        self.Conductors["dg2"] = Source(4160,0)
        self.Conductors["8"] = Bus(4160)

        self.Conductors["71"] = Bus(480,0.0040)

        self.Conductors["81"] = Bus(480,0.0040)

        self.Breakers["CB-S1"] = DHPBreaker(self.Conductors["ashe250"],self.Conductors["1"],True)
        self.Breakers["CB-S2"] = DHPBreaker(self.Conductors["ashe250"],self.Conductors["2"],True)
        self.Breakers["CB-S3"] = DHPBreaker(self.Conductors["ashe250"],self.Conductors["3"],True)

        brk_1 = DHPBreaker(line_side=self.Conductors["1"], load_side=None, closed=True)
        brk_2 = DHPBreaker(line_side=brk_1, load_side=self.Conductors["7"], closed=True)
        brk_1._load_side = brk_2

        self.Breakers["CB-1-7"] = brk_1
        self.Breakers["CB-7-1"] = brk_2

        brk_1 = DHPBreaker(line_side=self.Conductors["dg1"], load_side=None, closed=False)
        brk_2 = DHPBreaker(line_side=brk_1, load_side=self.Conductors["7"], closed=False)
        brk_1._load_side = brk_2

        self.Breakers["CB-DG17"] = brk_1
        self.Breakers["CB-7DG1"] = brk_2

        self.Conductors["TR-7-71"] = Transformer(4160, 0, ratio=0.115384615) #4160 to 480

        self.Breakers["CB-7-71"] = DHPBreaker(self.Conductors["7"],self.Conductors["TR-7-71"],True)
        self.Breakers["TR-7-71Output"] = Connection(self.Conductors["TR-7-71"],self.Conductors["71"])

        brk_1 = DHPBreaker(line_side=self.Conductors["3"], load_side=None, closed=True)
        brk_2 = DHPBreaker(line_side=brk_1, load_side=self.Conductors["8"], closed=True)
        brk_1._load_side = brk_2

        self.Breakers["CB-3-8"] = brk_1
        self.Breakers["CB-8-3"] = brk_2

        brk_1 = DHPBreaker(line_side=self.Conductors["dg2"], load_side=None, closed=False)
        brk_2 = DHPBreaker(line_side=brk_1, load_side=self.Conductors["8"], closed=False)
        brk_1._load_side = brk_2

        self.Breakers["CB-DG28"] = brk_1
        self.Breakers["CB-8DG2"] = brk_2

        self.Conductors["TR-8-81"] = Transformer(4160, 0, ratio=0.115384615) #4160 to 480

        self.Breakers["CB-8-81"] = DHPBreaker(self.Conductors["8"],self.Conductors["TR-8-81"],True)
        self.Breakers["TR-8-81Output"] = Connection(self.Conductors["TR-8-81"],self.Conductors["81"])

        self.Breakers["CB-1-2"] = DHPBreaker(self.Conductors["1"],self.Conductors["2"],False)

        self.Breakers["CB-S1"].CreateControls("CB-S1")
        self.Breakers["CB-1-7"].CreateControls("CB-1_7")
        self.Breakers["CB-7-1"].CreateControls("CB-7_1")
        self.Breakers["CB-DG17"].CreateControls("CB-DG17")
        self.Breakers["CB-7DG1"].CreateControls("CB-7DG1")
        self.Breakers["CB-7-71"].CreateControls("CB-7_71")

        self.Breakers["CB-S2"].CreateControls("CB-S2")

        self.Breakers["CB-S3"].CreateControls("CB-S3")
        self.Breakers["CB-3-8"].CreateControls("CB-3_8")
        self.Breakers["CB-8-3"].CreateControls("CB-8_3")
        self.Breakers["CB-DG28"].CreateControls("CB-DG28")
        self.Breakers["CB-8DG2"].CreateControls("CB-8DG2")
        self.Breakers["CB-8-81"].CreateControls("CB-8_81")

        self.BUS7VOLTS = Gauge("BUS7VOLTS")
        self.BUS7NORMALAMPS = Gauge("BUS7NORMALAMPS")

        self.BUS71VOLTS = Gauge("BUS71VOLTS")
        self.BUS71AMPS = Gauge("BUS71AMPS")

        self.BUS8VOLTS = Gauge("BUS8VOLTS")
        self.BUS8NORMALAMPS = Gauge("BUS8NORMALAMPS")

        self.BUS81VOLTS = Gauge("BUS81VOLTS")
        self.BUS81AMPS = Gauge("BUS81AMPS")

        devices.REGISTRY.add_device(self.BUS7VOLTS)
        devices.REGISTRY.add_device(self.BUS7NORMALAMPS)
        devices.REGISTRY.add_device(self.BUS71VOLTS)
        devices.REGISTRY.add_device(self.BUS71AMPS)

        devices.REGISTRY.add_device(self.BUS8VOLTS)
        devices.REGISTRY.add_device(self.BUS8NORMALAMPS)
        devices.REGISTRY.add_device(self.BUS81VOLTS)
        devices.REGISTRY.add_device(self.BUS81AMPS)

        self._data.Breakers = self.Breakers
        self._data.Conductors = self.Conductors

    def OnRegister(self,world:simulation.SimulationContext) -> None:

        world.SimulationStateRegistry.SetState("ElectricalAC",self._data)

    def GetConnectedBreakers(self, conductor: ElectricalConductor) -> list[Breaker]:
        return [
            breaker
            for breaker in self.Breakers.values()
            if breaker._load_side is conductor or breaker._line_side is conductor
        ]

    def OtherEnd(
        self, breaker: Breaker, current_conductor: ElectricalConductor
    ) -> ElectricalConductor | None:
        line, load = breaker.GetConnections()
        if line is current_conductor and isinstance(load, ElectricalConductor):
            return load
        if load is current_conductor and isinstance(line, ElectricalConductor):
            return line
        return None

    def GetSources(self) -> list[Source]:
        return [c for c in self.Conductors.values() if isinstance(c, Source)]

    def OnTick(self, world: simulation.SimulationContext, ctx: simulation.TickContext):
        for conductor in self.Conductors.values():
            conductor.ResetState()

        for breaker in self.Breakers.values():
            breaker._current_amps = 0.0
            if breaker.IsLoadSideLoad():
                breaker._load_side._voltage = 0.0
                breaker._load_side._frequency = 0.0

        # 2. Seed BFS from all sources inside self.Conductors;
        #    build a spanning tree (depth + parent) to prevent loops and double-counting
        depth: dict[ElectricalConductor, int] = {}
        parent: dict[ElectricalConductor, ElectricalConductor | None] = {}
        parent_breaker: dict[ElectricalConductor, Breaker] = {} #breaker that energized each conductor
        queue: deque[ElectricalConductor] = deque()

        for conductor in self.Conductors.values():
            if isinstance(conductor, Source):
                conductor._source = conductor
                conductor._feeders.add(conductor)
                depth[conductor] = 0
                parent[conductor] = None
                queue.append(conductor)

        while queue:
            current = queue.popleft()
            for breaker in self.GetConnectedBreakers(current):
                if not breaker.IsAllClosed():
                    continue

                neighbor = self.OtherEnd(breaker, current)
                if neighbor is None:
                    continue

                # Record every source that can reach this conductor without overwriting _source
                neighbor._feeders.update(current._feeders)
                if neighbor._source is None:
                    neighbor._source = current._source
                    neighbor._voltage = current.GetVoltage() - (neighbor._previous_amps*current._resistance) #TODO: breaker amps which makes this more accurate
                    neighbor._phase = current.GetPhase(ctx.Delta)
                    neighbor._frequency = current._frequency
                    depth[neighbor] = depth[current] + 1
                    parent[neighbor] = current
                    parent_breaker[neighbor] = breaker
                    queue.append(neighbor)

        # 3. Attach direct loads on closed load-side breakers to energized conductors
        load_breakers: list[tuple[Breaker, ElectricalLoad]] = []
        for conductor in depth.keys():
            for breaker in self.GetConnectedBreakers(conductor):
                line, load = breaker.GetConnections()
                if breaker.IsAllClosed() and line is conductor and isinstance(load, ElectricalLoad):
                    load._voltage = conductor.GetVoltage()
                    load._frequency = conductor._frequency
                    conductor.AddTickLoad(load)
                    load_breakers.append((breaker, load))

        # 4. Transfer loads from deepest/downstream conductors up to their parent
        #    in reverse depth order so each load is added at most once per ancestor
        ordered_nodes = sorted(depth.keys(), key=lambda c: depth[c], reverse=True)
        for node in ordered_nodes:
            p = parent[node]
            if p is not None:
                for load in node.GetAllLoads():
                    p.AddTickLoad(load)

        # calculate current
        for node in ordered_nodes:
            num_sources = max(1, len(node._feeders))
            scale = 1.0 / num_sources if isinstance(node, Source) else 1.0
            node.CalculateCurrent(load_scale=scale)

            if node in parent_breaker:
                for breaker in parent_breaker[node].GetSeries():
                    breaker._current_amps = node.GetCurrent()

        # current through breakers that feed loads directly
        for breaker, load in load_breakers:
            if load.GetVoltage() > 0:
                amps = load.GetApparentPower() / load.GetVoltage() #single phase
                for series_breaker in breaker.GetSeries():
                    series_breaker._current_amps = amps

        for breaker in self.Breakers.values():
            breaker.Auxiliary(ctx.Delta)

        #print(str(self.Conductors["ashe250"].GetCurrent()) + " TR-S Current")
        #print(str(self.Conductors["1"].GetVoltage()) + " SM-1 Voltage")
        #print(str(self.Conductors["1"].GetCurrent()) + " SM-1 Current")
        #print(str(self.Conductors["2"].GetVoltage()) + " SM-2 Voltage")
        #print(str(self.Conductors["2"].GetCurrent()) + " SM-2 Current")

        #print(str(self.Conductors["71"].GetVoltage()) + " SL-71 Voltage")

        self.BUS7VOLTS.set_field_value(0,np.double(self.Conductors["7"].GetVoltage()/1000))
        self.BUS7NORMALAMPS.set_field_value(0,np.double(self.Breakers["CB-7-1"].GetCurrent()/1000))

        self.BUS71VOLTS.set_field_value(0,np.double(self.Conductors["71"].GetVoltage()))
        self.BUS71AMPS.set_field_value(0,np.double(self.Breakers["CB-7-71"].GetCurrent()))

        self.BUS8VOLTS.set_field_value(0,np.double(self.Conductors["8"].GetVoltage()/1000))
        self.BUS8NORMALAMPS.set_field_value(0,np.double(self.Breakers["CB-8-3"].GetCurrent()/1000))

        self.BUS81VOLTS.set_field_value(0,np.double(self.Conductors["81"].GetVoltage()))
        self.BUS81AMPS.set_field_value(0,np.double(self.Breakers["CB-8-81"].GetCurrent()))