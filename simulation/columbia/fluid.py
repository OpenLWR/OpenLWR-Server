from __future__ import annotations
import math
import time
import heapq
import numpy as np
from numba import njit
from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from simulation.columbia.electrical.electrical_ac import ElectricalLoad, ElectricalConductor

ATMOSPHERIC_PRESSURE_PA = 101325.0   # absolute
ATMOSPHERIC_PRESSURE_PSI = 14.696
GRAVITY = 9.80665
AIR_GAS_CONSTANT = 287.05          # J/(kg K)
AIR_HEAT_RATIO = 1.4
WATER_BULK_MODULUS = 2.2e9         # Pa
STEAM_GAS_CONSTANT = 461.5         # J/(kg K)
WATER_HEAT_CAPACITY = 4186.0       # J/(kg K)
STEAM_HEAT_CAPACITY = 1860.0       # J/(kg K)
AIR_HEAT_CAPACITY = 718.0          # J/(kg K)
LATENT_HEAT_0C = 2.501e6           # J/kg
MIN_TEMPERATURE_K = 273.16
MAX_TEMPERATURE_K = 643.0          # limit of the density equation
BOILING_POINT_K = 373.124          # at atmospheric pressure
_topology = [0]  # bumped on every connection change
MIN_PRESSURE_PA = 611.0            # water vapour pressure at 0 °C

#hello google ai thanks for this function
@njit(cache=True)
def saturated_water_density(temp_c: float) -> float:
    """
    Calculate saturated liquid water density (kg/m^3) from 0 °C to 370 °C.
    Uses a fractional-power expansion in reduced temperature relative to the
    critical point (Tc = 647.096 K, rho_c = 322.0 kg/m^3).
    """
    if not (0.0 <= temp_c <= 370.0):
        raise ValueError("Temperature must be between 0 °C and 370 °C.")

    tc = 647.096  # Critical temperature in K
    rho_c = 322.0  # Critical density in kg/m^3
    tau = 1.0 - (temp_c + 273.15) / tc

    # IAPWS auxiliary saturation liquid density coefficients
    b1 = 1.99274064
    b2 = 1.09965342
    b3 = -0.510839303
    b4 = -1.75493479
    b5 = -45.5170352
    b6 = -6.74694450e5

    return rho_c * (
        1.0
        + b1 * (tau ** (1.0 / 3.0))
        + b2 * (tau ** (2.0 / 3.0))
        + b3 * (tau ** (5.0 / 3.0))
        + b4 * (tau ** (16.0 / 3.0))
        + b5 * (tau ** (43.0 / 3.0))
        + b6 * (tau ** (110.0 / 3.0))
    )

@njit(cache=True)
def saturation_pressure(temp_k: float) -> float:
    """Water vapour pressure in Pa (IAPWS auxiliary equation)."""
    tau = 1 - temp_k / 647.096
    series = (-7.85951783 * tau + 1.84408259 * tau ** 1.5 - 11.7866497 * tau ** 3
              + 22.6807411 * tau ** 3.5 - 15.9618719 * tau ** 4 + 1.80122502 * tau ** 7.5)
    return 22.064e6 * math.exp(647.096 / temp_k * series)

# Energy of each substance per kg, measured from liquid water at 0 °C
@njit(cache=True)
def water_energy(temp_k: float) -> float:
    return WATER_HEAT_CAPACITY * (temp_k - 273.15)

@njit(cache=True)
def steam_energy(temp_k: float) -> float:
    return LATENT_HEAT_0C + STEAM_HEAT_CAPACITY * (temp_k - 273.15)

@njit(cache=True)
def air_energy(temp_k: float) -> float:
    return AIR_HEAT_CAPACITY * (temp_k - 273.15)

@njit(cache=True)
def gas_pressure(volume: float, liquid_volume: float, gas_nrt: float) -> float:
    """Pressure of a closed space holding liquid and gas (gas_nrt = sum of m R T)."""
    if volume > liquid_volume:
        p = gas_nrt / (volume - liquid_volume)
        if p <= ATMOSPHERIC_PRESSURE_PA:  # water isn't squeezed below atmospheric
            return max(p, MIN_PRESSURE_PA)
    c = 1 / WATER_BULK_MODULUS
    a0 = 1 - ATMOSPHERIC_PRESSURE_PA * c
    qa, qb, qc = volume * c, volume * a0 - liquid_volume - gas_nrt * c, -gas_nrt * a0
    root = math.sqrt(qb * qb - 4 * qa * qc)
    p = (-qb + root) / (2 * qa) if qb <= 0 else 2 * qc / (-qb - root)
    return max(p, MIN_PRESSURE_PA)

class TankRect:
    gas_constant = AIR_GAS_CONSTANT

    def __init__(self, length: float, width: float, height: float, initial_mass: float,
                 open_top: bool, initial_gas_mass: float = None, temperature_k: float = 293.15,
                 start_full: bool = False):
        self.length = length
        self.width = width
        self.height = height
        self.mass = initial_mass                 # kg
        self.open_top = open_top
        self._initial_gas_mass = initial_gas_mass  # kg of air; None = start at atmospheric
        self.temperature = temperature_k
        self.start_full = start_full             # fill with water, ignoring initial_mass
        self.tank_volume = length * width * height * 1000  # litres
        self.connections: dict = {}
        self._charge_gas()

    heat_input_w = 0.0
    nozzle_m2 = None  # size limit on every line into this tank; None is no limit
    steam_mass = 0.0  # kg
    air_mass = 0.0    # kg

    def _gas_volume_now(self):  # m^3
        return max(self.tank_volume / 1000 - self.mass / self.get_density_m3(), 0)

    def _charge_gas(self):
        """Fill the gas space with saturated steam, plus air up to atmospheric."""
        if self.start_full:  # no gas space at all
            self.mass = self.tank_volume / 1000 * self.get_density_m3()
            self.steam_mass = self.air_mass = 0.0
            return
        space = self._gas_volume_now()
        self.steam_mass = (saturation_pressure(self.temperature) * space
                           / (STEAM_GAS_CONSTANT * self.temperature))
        if self._initial_gas_mass is not None:
            self.air_mass = self._initial_gas_mass
        else:
            self.set_pressure(ATMOSPHERIC_PRESSURE_PA)

    def set_pressure(self, pressure_pa: float):
        """Add or vent air until the gas space is at pressure_pa (absolute). Can't
        go below the steam pressure, and does nothing to a completely full tank."""
        partial = max(pressure_pa - saturation_pressure(self.temperature), 0)
        self.air_mass = partial * self._gas_volume_now() / (AIR_GAS_CONSTANT * self.temperature)

    @property
    def gas_mass(self):
        return self.air_mass + self.steam_mass

    @property
    def gas_constant(self):
        if self.gas_mass <= 0:
            return AIR_GAS_CONSTANT
        return ((self.air_mass * AIR_GAS_CONSTANT + self.steam_mass * STEAM_GAS_CONSTANT)
                / self.gas_mass)

    @property
    def pressure(self):
        """Pressure above the liquid, Pa absolute."""
        if self.open_top:
            return ATMOSPHERIC_PRESSURE_PA
        return gas_pressure(self.tank_volume / 1000, self.mass / self.get_density_m3(),
                            self.gas_mass * self.gas_constant * self.temperature)

    def energy(self) -> float:
        """Joules held, measured from liquid water at 0 °C."""
        if self.open_top:
            return self.mass * water_energy(self.temperature)
        return (self.mass * water_energy(self.temperature)
                + self.steam_mass * steam_energy(self.temperature)
                + self.air_mass * air_energy(self.temperature))

    def port_pressure(self, level_m: float):
        """Pressure at a port: gas pressure plus any water above it."""
        level = self.get_level_m()
        if not self.open_top:
            level = min(level, self.height)
        return self.pressure + self.get_density_m3() * GRAVITY * max(level - level_m, 0)

    def get_density(self):      # kg/L
        return self.get_density_m3() / 1000

    def get_density_m3(self):   # kg/m^3
        return saturated_water_density(self.temperature - 273.15)

    def add_fluid(self, mass: float):
        self.mass += mass

    def remove_fluid(self, mass: float):
        self.mass = max(self.mass - mass, 0)

    def get_fluid_mass(self):
        return self.mass

    def get_fluid_volume(self):  # litres
        return self.mass / self.get_density()

    def get_level_m(self):
        return (self.get_fluid_volume() / self.tank_volume) * self.height

    def get_port_level(self, node: Pipe):
        return self.connections.get(node, {}).get("level", 0)

    def get_mass_above(self, level_m: float):
        mass_below = level_m * self.length * self.width * self.get_density_m3()
        return max(self.mass - mass_below, 0)

    def connect(self, node: Pipe, level_m: float):
        self.connections[node] = {"node": node, "level": level_m}
        _topology[0] += 1

    def connect_outlet(self, pipe: Pipe, level_m: float = 0):
        """Water leaves this tank through pipe."""
        self.connect(pipe, level_m)
        pipe.input_connection = self

    def connect_inlet(self, pipe: Pipe, level_m: float = 0):
        """Water enters this tank from pipe."""
        self.connect(pipe, level_m)
        pipe.output_connection = self

    def connect_high_point(self, node: Pipe):
        self.connect(node, self.height)

    def connect_low_point(self, node: Pipe):
        self.connect(node, 0)

class TankCylinder(TankRect):
    """Upright cylindrical tank."""
    def __init__(self, diameter: float, height: float, initial_mass: float,
                 open_top: bool, initial_gas_mass: float = None, temperature_k: float = 293.15,
                 start_full: bool = False):
        # length and width don't apply to a cylinder, so volume is set below
        super().__init__(0, 0, height, initial_mass, open_top, initial_gas_mass, temperature_k, start_full)
        self.diameter = diameter
        self.tank_volume = math.pi * (diameter / 2) ** 2 * height * 1000  # litres
        self._charge_gas()

    def get_mass_above(self, level_m: float):
        level_m = min(max(level_m, 0), self.height)
        mass_below = math.pi * (self.diameter / 2) ** 2 * level_m * self.get_density_m3()
        return max(self.mass - mass_below, 0)

class Header(TankCylinder):
    """Cylinder lying on its side. Levels are measured up from the bottom."""
    def __init__(self, diameter: float, length: float, initial_mass: float,
                 open_top: bool, initial_gas_mass: float = None, temperature_k: float = 293.15,
                 start_full: bool = False):
        # the height of a sideways cylinder is its diameter
        super().__init__(diameter, diameter, initial_mass, open_top, initial_gas_mass, temperature_k,
                         start_full)
        self.length = length
        self.tank_volume = math.pi * (diameter / 2) ** 2 * length * 1000  # litres
        self._charge_gas()

    def volume_below(self, level_m: float):
        """Volume in m^3 below level_m (area of a circular segment x length)."""
        r = self.diameter / 2
        h = min(max(level_m, 0), self.diameter)
        area = r ** 2 * math.acos((r - h) / r) - (r - h) * math.sqrt(2 * r * h - h ** 2)
        return area * self.length

    def get_level_m(self):
        # No simple inverse for the segment formula, so bisect. Caps at full.
        volume = self.mass / self.get_density_m3()
        key = (volume, self.diameter, self.length)
        if key == getattr(self, "_level_key", None):
            return self._level
        low, high = 0.0, self.diameter
        for _ in range(40):
            mid = (low + high) / 2
            if self.volume_below(mid) < volume:
                low = mid
            else:
                high = mid
        self._level_key, self._level = key, (low + high) / 2
        return self._level

    def get_mass_above(self, level_m: float):
        return max(self.mass - self.volume_below(level_m) * self.get_density_m3(), 0)

class BoilerTank(TankCylinder):
    """Upright cylinder with a heat source."""
    steam_rate_kgs = 0.0  # net boiling; negative while condensing

    def set_heat_input(self, watts: float):
        self.heat_input_w = watts

class Atmosphere:
    """An endless source and sink of air. Give it a higher pressure to act as a
    compressed air supply. Water sent here leaves the simulation."""
    open_top = True
    gas_constant = AIR_GAS_CONSTANT

    def __init__(self, pressure_pa: float = ATMOSPHERIC_PRESSURE_PA, temperature_k: float = 293.15):
        self.pressure = pressure_pa
        self.temperature = temperature_k
        self.mass = 0.0       # total water drained here
        self.gas_mass = 0.0   # net gas received
        self.air_mass = 0.0
        self.steam_mass = 0.0
        self.connections: dict = {}

    def port_pressure(self, level_m: float):
        return self.pressure

    def get_mass_above(self, level_m: float):
        return 0.0

    def get_port_level(self, node: Pipe):
        return self.connections.get(node, 0)

    def connect_outlet(self, pipe: Pipe, level_m: float = 0):
        self.connections[pipe] = level_m
        _topology[0] += 1
        pipe.input_connection = self

    def connect_inlet(self, pipe: Pipe, level_m: float = 0):
        self.connections[pipe] = level_m
        _topology[0] += 1
        pipe.output_connection = self

class Pipe:
    one_way = False  # True blocks reverse flow through the whole line

    def __init__(self, diameter: float):
        self.diameter = diameter
        self.area_m2 = math.pi * ((diameter / 2) ** 2)
        self.input_connection: TankRect | Pipe = None
        self.output_connection: TankRect | Pipe = None
        self.flow_m3s = 0.0       # last water flow
        self.gas_flow_kgs = 0.0   # last gas flow
        self.phase = None         # "water", "gas" or None

    def connect_input(self, node: TankRect | Pipe | Compressor):
        if isinstance(node, Compressor):
            return node.connect_output(self)
        _topology[0] += 1
        self.input_connection = node
        if isinstance(node, Pipe):
            node.output_connection = self

    def connect_output(self, node: TankRect | Pipe | Compressor):
        if isinstance(node, Compressor):
            return node.connect_input(self)
        _topology[0] += 1
        self.output_connection = node
        if isinstance(node, Pipe):
            node.input_connection = self

    def get_all_pipes_in_series(self):
        """Every pipe upstream of this one, nearest first."""
        node = self.input_connection
        in_series = []
        while isinstance(node, Pipe):
            in_series.append(node)
            node = node.input_connection
        return in_series

    def get_ultimate_input(self):
        node = self.input_connection
        while isinstance(node, Pipe):
            node = node.input_connection
        return node

    def get_ultimate_output(self):
        node = self.output_connection
        while isinstance(node, Pipe):
            node = node.output_connection
        return node

    def flow_area(self):
        return self.area_m2

    def head_curve(self):
        """(shutoff pressure Pa, droop Pa/(m^3/s)^2). Plain pipes add no pressure."""
        return 0.0, 0.0

    def _line(self):
        return [self] + self.get_all_pipes_in_series()

class Valve(Pipe):
    prime_mover: PrimeMover | None
    rotations_required: float
    load_percent = 50.0  # torque needed to turn the stem, percent of motor rating

    def __init__(self, diameter: float, percent_open: float = 100.0,
                 prime_mover: PrimeMover | None = None, rotations_required: float = 1):
        """rotations_required is the number of motor revolutions from fully closed
        to fully open, so stroke time follows from motor speed."""
        super().__init__(diameter)
        self.set_percent_open(percent_open)
        self.prime_mover = prime_mover
        self.rotations_required = rotations_required
        self.direction = 1  # which way the mover drives: 1 opens, -1 closes

    def set_percent_open(self, percent_open: float):
        """0 to 100"""
        self.percent_open = min(max(percent_open, 0.0), 100.0)

    def get_percent_open(self) -> float:
        return self.percent_open

    def flow_area(self):
        return self.area_m2 * self.percent_open / 100.0

    def update_drive(self, delta: float):
        """Turn the stem. Does nothing without a prime mover."""
        if self.prime_mover is None:
            return
        if isinstance(self.prime_mover, FluidOperator):  # moves the stem itself
            self.set_percent_open(self.prime_mover.stroke(delta, self.percent_open))
            return
        # driving into the end of travel locks the shaft, which stalls a motor
        at_end = self.percent_open >= 100 if self.direction > 0 else self.percent_open <= 0
        self.prime_mover.update(delta, self.load_percent, constant_torque=True, locked=at_end)
        if at_end:
            return
        turns = self.prime_mover.GetSpeed(self.load_percent) * delta / 60
        self.set_percent_open(self.percent_open
                              + self.direction * 100 * turns / self.rotations_required)

class CheckValve(Valve):
    """Only lets water and gas through from its input to its output. Works anywhere
    in a line. It can still be closed or throttled, like a stop check valve."""
    one_way = True

class ReliefValve(Valve):
    """Spring loaded valve worked by the pressure across its line. Starts to lift at
    set_pressure_pa, is fully open at full_lift times that, and shuts again at reseat
    times it. Connect it from the protected tank to wherever it discharges."""
    STEM_SECONDS = 0.1  # response time; without it the valve hunts on a full water line

    def __init__(self, diameter: float, set_pressure_pa: float,
                 full_lift: float = 1.1, reseat: float = 0.95):
        super().__init__(diameter, 0)
        self.set_pressure_pa = set_pressure_pa
        self.full_lift = full_lift
        self.reseat = reseat

    def update_drive(self, delta: float):
        inlet, outlet = self.get_ultimate_input(), self.get_ultimate_output()
        first, last = (self.get_all_pipes_in_series() or [self])[-1], self
        while isinstance(last.output_connection, Pipe):
            last = last.output_connection
        across = (inlet.port_pressure(inlet.get_port_level(first))
                  - outlet.port_pressure(outlet.get_port_level(last))) / self.set_pressure_pa
        # lifting takes more pressure than staying open does
        lifting = 100 * (across - 1) / (self.full_lift - 1)
        # it drops to 5% open, then snaps shut, or it would never quite seat
        closing = 5 + 95 * (across - self.reseat) / (self.full_lift - self.reseat)
        if across <= self.reseat:
            closing = 0
        goal = min(max(self.percent_open, lifting), closing, 100)
        lift = goal + (self.percent_open - goal) * math.exp(-delta / self.STEM_SECONDS)
        self.set_percent_open(0 if goal <= 0 and lift < 1 else lift)

class PrimeMover:
    rated_speed: float = 1800.0

    def update(self, delta: float, percent_load: float,
               constant_torque: bool = False, locked: bool = False):
        pass

    def GetSpeed(self, percent_load: float):
        return self.rated_speed

class ElectricalMotor(PrimeMover):
    """Three phase induction motor. percent_load is the torque the load would
    need at rated speed, as a percent of rated torque. It is assumed to vary
    with speed squared, as a centrifugal pump's does."""
    speed: float = 0          # rpm
    rated_speed: float
    rated_omega: float

    BREAKDOWN_TORQUE = 2.5    # multiples of rated torque
    LOCKED_TORQUE = 1.5
    LOCKED_CURRENT = 6.0      # multiples of rated current
    MAGNETIZING_CURRENT = 0.35
    EFFICIENCY = 0.93
    POWER_FACTOR = 0.86

    def __init__(self, rated_speed: float, rated_voltage: float, rated_frequency: float,
                 rated_horsepower: float, inertia: float = None):
        self.rated_speed = rated_speed
        self.rated_voltage = rated_voltage
        self.rated_frequency = rated_frequency
        self.rated_horsepower = rated_horsepower

        self.electrical_load = ElectricalLoad(0,0,1)

        self.rated_omega = rated_speed * (2 * math.pi / 60)
        self.rated_power = rated_horsepower * 745.7
        self.rated_torque = self.rated_power / self.rated_omega

        # the nameplate speed is a little under synchronous speed; that gap is slip
        self.poles = 2 * int(60 * rated_frequency / rated_speed)
        sync = 120 * rated_frequency / max(self.poles, 2)
        self.rated_slip = 1 - rated_speed / sync
        if not 0.002 < self.rated_slip < 0.15:
            raise ValueError("rated_speed must be the full load speed, e.g. 1780 rather than 1800")
        b = self.BREAKDOWN_TORQUE
        self.breakdown_slip = self.rated_slip * (b + math.sqrt(b * b - 1))

        # motor plus load, kg m^2; the default stores 1 s of rated power
        self.inertia = inertia or 2 * self.rated_power / self.rated_omega ** 2
        self.omega = 0.0      # rad/s
        self.voltage = 0.0    # read from electrical_load every update
        self.frequency = 0.0
        self.stalled = False
        self.current_a = self.real_power_w = self.reactive_power_var = 0.0

    def _sync_omega(self):
        return 4 * math.pi * self.frequency / self.poles

    def _flux(self):
        """Volts per hertz relative to rated, limited by saturation."""
        ratio = (self.voltage / self.rated_voltage) / (self.frequency / self.rated_frequency)
        return min(ratio, 1.1)

    def _breakdown_slip(self):
        return min(self.breakdown_slip * self.rated_frequency / self.frequency, 1.0)

    def torque(self, omega: float):
        """Electrical torque in Nm at this shaft speed."""
        sync = self._sync_omega()
        slip = (sync - omega) / sync
        peak_slip = self._breakdown_slip()
        if slip <= peak_slip:
            per_unit = (2 * self.BREAKDOWN_TORQUE * slip * peak_slip
                        / (slip ** 2 + peak_slip ** 2))
        else:  # slope from breakdown torque down to locked rotor torque
            x = min((slip - peak_slip) / (1 - peak_slip), 1.0)
            per_unit = self.BREAKDOWN_TORQUE + x * (self.LOCKED_TORQUE - self.BREAKDOWN_TORQUE)
        return per_unit * self.rated_torque * self._flux() ** 2

    def update(self, delta: float, percent_load: float,
               constant_torque: bool = False, locked: bool = False):
        """constant_torque is for a valve actuator: load doesn't vary with speed,
        and its gearing holds position without power. locked means a jammed shaft."""
        # the breaker sets these, and both are 0 while it is open
        self.voltage = self.electrical_load.GetVoltage()
        self.frequency = self.electrical_load.GetFrequency()
        energized = self.voltage > 0 and self.frequency > 0
        full_load = self.rated_torque * percent_load / 100

        def load_at(omega):
            speed_factor = 1 if constant_torque else (omega / self.rated_omega) ** 2
            # 3% of rated torque is friction and windage
            return full_load * speed_factor + 0.03 * self.rated_torque

        if locked or (constant_torque and not energized):
            self.omega = 0.0
        else:
            steps = max(1, math.ceil(delta / 0.005))  # small steps keep this stable
            dt = delta / steps
            for _ in range(steps):
                drive = self.torque(self.omega) if energized else 0.0
                self.omega = max(self.omega + (drive - load_at(self.omega)) / self.inertia * dt, 0.0)

        self.speed = self.omega * 60 / (2 * math.pi)
        self._update_electrical(energized)
        self.stalled = energized and (locked or (
            self.omega < self._sync_omega() * (1 - self._breakdown_slip())
            and self.torque(self.omega) <= load_at(self.omega) * 1.001))

    def _update_electrical(self, energized):
        if not energized:
            self.current_a = self.real_power_w = self.reactive_power_var = 0.0
        else:
            sync = self._sync_omega()
            flux = self._flux()
            x = (sync - self.omega) / sync * self.frequency / self.rated_frequency / (6.2 * self.rated_slip)
            load_part = self.LOCKED_CURRENT * abs(x) / math.sqrt(1 + x * x)
            current = flux * math.hypot(load_part, self.MAGNETIZING_CURRENT * flux ** 2)
            rated_va = self.rated_power / (self.EFFICIENCY * self.POWER_FACTOR)
            self.current_a = current * rated_va / (math.sqrt(3) * self.rated_voltage)
            va = math.sqrt(3) * self.voltage * self.current_a
            power = self.torque(self.omega) * sync / 0.96 + 0.02 * self.rated_power * flux ** 2
            self.real_power_w = max(min(power, va), -va)
            self.reactive_power_var = math.sqrt(max(va ** 2 - self.real_power_w ** 2, 0))

        watts = max(self.real_power_w, 0.0)
        va = math.hypot(self.real_power_w, self.reactive_power_var)
        self.electrical_load.SetDemand(watts, watts / va if watts > 0 else 1.0)

    def GetSpeed(self, percent_load: float):
        """Shaft speed in rpm. update() is what advances it."""
        return self.speed

class Solenoid:
    """Solenoid pilot valve with its own control relay. Wire it to a bus with connect(),
    then work the relay with SetCoilDemand() from the control switch or trip logic."""
    PICKUP = 0.85   # fraction of rated voltage needed to pull in
    DROPOUT = 0.4   # and to stay in

    def __init__(self, rated_voltage: float = 120, watts: float = 20):
        self.rated_voltage = rated_voltage
        self.watts = watts
        self.electrical_load = ElectricalLoad(0, 0, 1)
        self.source: ElectricalConductor = None
        self.relay_closed = False
        self.energized = False

    def connect(self, conductor: ElectricalConductor):
        """Power the solenoid from this conductor, in place of any earlier one."""
        if self.source is not None:
            self.source._direct_loads.remove(self.electrical_load)
        self.source = conductor
        conductor.AddDirectLoad(self.electrical_load)

    def SetCoilDemand(self, demand: bool):
        self.relay_closed = demand

    def update(self):
        powered = self.relay_closed and self.source is not None
        volts = self.source.GetVoltage() / self.rated_voltage if powered else 0.0
        self.energized = volts >= (self.DROPOUT if self.energized else self.PICKUP)
        self.electrical_load.SetDemand(self.watts * volts ** 2, 1.0)

class FluidOperator(PrimeMover):
    """Spring return piston operator. Energized solenoids line the cylinder up to the
    supply, otherwise it vents and the spring takes the valve to its fail position.
    Use AirOperator or HydraulicOperator."""
    RATED_PRESSURE_PA: float    # gauge
    FILL_SECONDS: float         # time constant for cylinder pressure
    # default spring range, percent of rated pressure
    SPRING_START, SPRING_END = 30.0, 60.0

    def __init__(self, solenoids: list[Solenoid] = None, supply: TankRect | Atmosphere = None,
                 stroke_seconds: float = 5, fail_seconds: float = None, fails_open: bool = False,
                 needs_all: bool = False, cylinder_litres: float = 5,rated_pressure_pa: float = None,
                 spring_start_pa: float = None, spring_end_pa: float = None):
        """supply is any tank, header or Atmosphere; None is an endless supply at rated
        pressure. fail_seconds is the spring's stroke time, if different. With several
        solenoids any one holds the valve, unless needs_all.

        Pass solenoids=[] for a servo valve with no solenoid, which goes wherever demand
        says for as long as it has pressure. It starts with demand at its fail position.

        The spring range is in gauge pressure: at spring_start_pa and below the valve is in
        its fail position, at spring_end_pa and above it is fully stroked, and in between it
        sits partway."""
        self.solenoids = [Solenoid()] if solenoids is None else solenoids
        if rated_pressure_pa is not None:
            self.RATED_PRESSURE_PA = rated_pressure_pa
        self.spring_start_pa = (self.RATED_PRESSURE_PA * self.SPRING_START / 100
                                if spring_start_pa is None else spring_start_pa)
        self.spring_end_pa = (self.RATED_PRESSURE_PA * self.SPRING_END / 100
                              if spring_end_pa is None else spring_end_pa)
        if self.spring_end_pa <= self.spring_start_pa:
            raise ValueError("spring_end_pa must be above spring_start_pa")
        self.supply = supply or Atmosphere(ATMOSPHERIC_PRESSURE_PA + self.RATED_PRESSURE_PA)
        self.stroke_seconds = stroke_seconds
        self.fail_seconds = fail_seconds or stroke_seconds
        self.fails_open = fails_open
        self.needs_all = needs_all
        self.cylinder_litres = cylinder_litres
        # percent open for a servo or throttling valve; None strokes fully
        self.demand = None if self.solenoids else (100.0 if fails_open else 0.0)
        self.pressure = None    # in the cylinder, Pa absolute; set to suit the valve at first

    def is_admitting(self):
        if not self.solenoids:  # servo only
            return True
        states = [s.energized for s in self.solenoids]
        return all(states) if self.needs_all else any(states)

    def stroke(self, delta: float, percent_open: float) -> float:
        """Advance by delta seconds and return the valve's new percent open."""
        for solenoid in self.solenoids:
            solenoid.update()
        # travel is percent away from the fail position
        travel = 100 - percent_open if self.fails_open else percent_open
        if self.pressure is None:
            self.pressure = self.supply.pressure if travel > 0 else ATMOSPHERIC_PRESSURE_PA

        admitting = self.is_admitting()
        target = self.supply.pressure if admitting else ATMOSPHERIC_PRESSURE_PA
        rise = (target - self.pressure) * (1 - math.exp(-delta / self.FILL_SECONDS))
        self.pressure += rise

        # the spring balances the piston somewhere along the stroke
        balance = (100 * (self.pressure - ATMOSPHERIC_PRESSURE_PA - self.spring_start_pa)
                   / (self.spring_end_pa - self.spring_start_pa))
        goal = min(max(balance, 0.0), 100.0)
        demand = self._wanted()
        if demand is not None:
            goal = min(goal, max(100 - demand if self.fails_open else demand, 0.0))
        moved = min(max(self._ease(goal - travel, delta), -100 * delta / self._return_seconds()),
                    100 * delta / self._stroke_seconds())
        if admitting and not self.supply.open_top:
            moved = self._draw(rise, moved)
        travel += moved
        return 100 - travel if self.fails_open else travel

    def _wanted(self) -> float | None:
        """Percent open to go to; None strokes fully."""
        return self.demand

    def _ease(self, error: float, delta: float) -> float:
        """How much of the remaining travel to try to cover this tick."""
        return error

    def _stroke_seconds(self) -> float:
        """Full stroke time away from the fail position."""
        return self.stroke_seconds

    def _return_seconds(self) -> float:
        """Full stroke time towards the fail position."""
        return self.fail_seconds

    def _draw(self, rise: float, moved: float) -> float:
        """Take what was used out of the supply tank. Returns the travel it allows."""
        return moved

class AirOperator(FluidOperator):
    RATED_PRESSURE_PA = 551581  # 80 psig
    FILL_SECONDS = 0.3

    def _draw(self, rise, moved):
        kg = rise * self.cylinder_litres / 1000 / (AIR_GAS_CONSTANT * self.supply.temperature)
        self.supply.air_mass = max(self.supply.air_mass - kg, 0.0)
        return moved

class DoubleActingAirOperator(AirOperator):
    """Air operator without a spring, which fails as is. One solenoid sends air to open
    the valve and the other to close it, and a side vents while its solenoid is off.
    With neither or both energized, or without enough air, the valve stays put."""
    MOVING_PRESSURE = 50.0  # percent of rated pressure, between the sides, to move the valve

    def __init__(self, open_solenoid: Solenoid, close_solenoid: Solenoid,
                 supply: TankRect | Atmosphere = None, stroke_seconds: float = 5,
                 cylinder_litres: float = 5):
        super().__init__([open_solenoid, close_solenoid], supply, stroke_seconds,
                         cylinder_litres=cylinder_litres)
        self.open_solenoid = open_solenoid
        self.close_solenoid = close_solenoid
        self.open_pressure = self.close_pressure = ATMOSPHERIC_PRESSURE_PA  # each side, absolute

    def _fill(self, solenoid: Solenoid, pressure: float, delta: float) -> float:
        solenoid.update()
        target = self.supply.pressure if solenoid.energized else ATMOSPHERIC_PRESSURE_PA
        rise = (target - pressure) * (1 - math.exp(-delta / self.FILL_SECONDS))
        if solenoid.energized and not self.supply.open_top:
            self._draw(rise, 0)
        return pressure + rise

    def stroke(self, delta: float, percent_open: float) -> float:
        self.open_pressure = self._fill(self.open_solenoid, self.open_pressure, delta)
        self.close_pressure = self._fill(self.close_solenoid, self.close_pressure, delta)
        push = 100 * (self.open_pressure - self.close_pressure) / self.RATED_PRESSURE_PA
        if abs(push) < self.MOVING_PRESSURE:
            return percent_open
        return percent_open + math.copysign(100 * delta / self.stroke_seconds, push)

class HydraulicOperator(FluidOperator):
    """The supply tank's water stands in for the hydraulic fluid. Leave it a gas space
    (an accumulator), because a completely full tank loses all pressure at once.

    supply is the DEH header, which strokes the valve. trip_header, if given, is the
    emergency trip (ETS) header. The operator feeds it from supply through a small orifice
    and a check valve, so opening a dump valve anywhere on the header empties it faster
    than the operators can fill it. That feed runs whenever the steam valve is simulated.

    Trip header pressure holds the operator's own dump valve shut. Below trip_pressure_pa
    (gauge, half of rated by default) it opens, and the valve strokes in trip_seconds
    whatever demand says: to its fail position, or fully open with trip_opens, which is
    for turbine bypass valves. Energizing reset_solenoid cuts the operator off from the
    trip header and puts the servo back in control.

    The servo's flow is proportional to how far the valve is from demand, so it slows down
    as it arrives. servo_seconds is that time constant; a longer one steadies a control
    loop that hunts. stroke_seconds and fail_seconds still limit the speed.

    Fluid leaving the cylinder goes to the drain tank, or is lost without one."""
    RATED_PRESSURE_PA = 11.0e6  # 1600 psig
    FILL_SECONDS = 0.05

    def __init__(self, solenoids: list[Solenoid] = None, supply: TankRect | Atmosphere = None,
                 stroke_seconds: float = 5, fail_seconds: float = None,
                 trip_header: TankRect | Atmosphere = None, trip_pressure_pa: float = None,
                 trip_seconds: float = 0.15, drain: TankRect = None,
                 trip_opens: bool = False, reset_solenoid: Solenoid = None,
                 trip_orifice_m: float = 0.0008, servo_seconds: float = 1.0, **settings):
        """The other settings are the same as FluidOperator's."""
        super().__init__(solenoids, supply, stroke_seconds, fail_seconds, **settings)
        self.trip_header = trip_header
        self.trip_pressure_pa = (self.RATED_PRESSURE_PA / 2 if trip_pressure_pa is None
                                 else trip_pressure_pa)
        self.trip_seconds = trip_seconds
        self.drain = drain
        self.trip_opens = trip_opens
        self.reset_solenoid = reset_solenoid
        self.trip_feed = CheckValve(trip_orifice_m)
        self.servo_seconds = servo_seconds

    def get_pipes(self):
        """The line feeding the trip header."""
        if not isinstance(self.supply, TankRect) or not isinstance(self.trip_header, TankRect):
            return []
        if (self.trip_feed.input_connection is not self.supply
                or self.trip_feed.output_connection is not self.trip_header):
            self.supply.connect_outlet(self.trip_feed)
            self.trip_header.connect_inlet(self.trip_feed)
        return [self.trip_feed]

    def is_isolated(self) -> bool:
        return self.reset_solenoid is not None and self.reset_solenoid.energized

    def is_tripped(self) -> bool:
        return (self.trip_header is not None and not self.is_isolated()
                and self.trip_header.pressure - ATMOSPHERIC_PRESSURE_PA < self.trip_pressure_pa)

    def is_admitting(self):
        if self.is_tripped():
            return self.trip_opens
        return super().is_admitting()

    def _wanted(self):
        if self.trip_opens and self.is_tripped():
            return 0.0 if self.fails_open else 100.0
        return self.demand

    def _ease(self, error, delta):
        # only the servo eases in; dumping, tripping and plain open/close don't
        if (self.demand is None or self.servo_seconds <= 0 or abs(error) < 0.02
                or not super().is_admitting() or self.is_tripped()):
            return error
        return error * (1 - math.exp(-delta / self.servo_seconds))

    def _stroke_seconds(self):
        return self.trip_seconds if self.is_tripped() else self.stroke_seconds

    def _return_seconds(self):
        return self.trip_seconds if self.is_tripped() else self.fail_seconds

    def stroke(self, delta: float, percent_open: float) -> float:
        if self.reset_solenoid is not None:
            self.reset_solenoid.update()
        self.trip_feed.set_percent_open(0 if self.is_isolated() else 100)
        new = super().stroke(delta, percent_open)
        returned = new - percent_open if self.fails_open else percent_open - new
        if returned > 0 and self.drain is not None:
            self.drain.add_fluid(self.cylinder_litres * returned / 100 * self.drain.get_density())
        return new

    def _draw(self, rise, moved):
        if moved > 0:
            kg_per_percent = self.cylinder_litres / 100 * self.supply.get_density()
            moved = min(moved, self.supply.mass / kg_per_percent)  # out of fluid
            self.supply.remove_fluid(moved * kg_per_percent)
        return moved

class Pump(Pipe):
    """Centrifugal pump. The curve passes through the rated point
    (normal_flow_ls, normal_pressure_pa) and rises to shutoff_ratio times the rated
    pressure at no flow. It scales with speed by the affinity laws. A ratio just over 1
    gives nearly constant pressure, like a pressure compensated hydraulic pump."""

    def __init__(self, NormalFlowLs: float, NormalPressurePa: float,
                 prime_mover: PrimeMover, diameter: float = 0.1,
                 shutoff_ratio: float = 4 / 3):
        super().__init__(diameter)
        if shutoff_ratio <= 1:
            raise ValueError("shutoff_ratio must be above 1")
        self.shutoff_ratio = shutoff_ratio
        self.normal_flow_ls = NormalFlowLs
        self.normal_pressure_pa = NormalPressurePa
        self.prime_mover = prime_mover
        self.percent_load = 100.0

    efficiency = 0.75

    @property
    def speed(self):
        return self.prime_mover.GetSpeed(self.percent_load)

    def update_drive(self, delta: float):
        """Work out the shaft load from the last flow, then advance the motor."""
        motor_power = getattr(self.prime_mover, "rated_power", None)
        if motor_power:
            ratio = max(self.speed / self.prime_mover.rated_speed, 0.05)
            rated_flow = self.normal_flow_ls / 1000
            # flow this would be at rated speed; a pump full of gas or air is unloaded
            q = min(max(self.flow_m3s, 0) / ratio / rated_flow, 2.0)
            factor = 0.1 if self.phase == "gas" else 0.4 + 0.6 * q
            shaft = rated_flow * self.normal_pressure_pa / self.efficiency * factor
            self.percent_load = 100 * shaft / motor_power
        self.prime_mover.update(delta, self.percent_load)

    def head_curve(self):
        ratio = self.speed / self.prime_mover.rated_speed
        if ratio <= 0:
            return 0.0, 0.0   # not turning: behaves like a plain pipe
        rated_flow = self.normal_flow_ls / 1000
        shutoff = self.shutoff_ratio * self.normal_pressure_pa * ratio ** 2
        droop = (self.shutoff_ratio - 1) * self.normal_pressure_pa / rated_flow ** 2
        return shutoff, droop

    # TODO: cavitation / NPSH

class Compressor:
    """Positive displacement air compressor with an aftercooler and a discharge check
    valve. Each side connects to a tank, or to any number of pipes and valves. It draws
    from the atmosphere if nothing is connected to its input. Registering it also
    simulates the lines connected to it.

    Lines meet at a small chamber on that side of the machine, so input_connection and
    output_connection are always tanks, and their pressures are suction and discharge.

    NormalFlowLs is free air drawn in at rated speed (1 scfm = 0.472 L/s), and
    NormalPressurePa the rated discharge pressure, gauge. It keeps pumping above that
    for as long as the motor can turn it, so give the receiver a ReliefValve."""
    EFFICIENCY = 0.6        # against ideal isothermal compression
    UNLOADED_POWER = 0.25   # fraction of rated power used while running unloaded
    NOZZLE_SPEED = 30.0     # m/s at rated flow, which sizes the machine's own connections
    # Chamber volume: seconds of rated flow, plus metres of nozzle for each line. Smaller
    # ones let a single tick's flow swamp them, and the solver then hunts.
    CHAMBER_SECONDS = 0.25
    CHAMBER_METRES = 8

    def __init__(self, NormalFlowLs: float, NormalPressurePa: float,
                 prime_mover: PrimeMover):
        self.normal_flow_ls = NormalFlowLs
        self.normal_pressure_pa = NormalPressurePa
        self.prime_mover = prime_mover
        self.input_connection: TankRect | Atmosphere = Atmosphere()
        self.output_connection: TankRect | Atmosphere = None
        self._suction = self._discharge = None  # chambers, made when a pipe is connected
        self.loaded = True        # False runs the motor without delivering air
        self.gas_flow_kgs = 0.0   # delivered to output_connection
        self.percent_load = 0.0

    def _chamber(self, tank: TankRect | None, pipe: Pipe) -> TankRect:
        """The chamber for one side, made or enlarged to take another pipe."""
        flow = self.normal_flow_ls / 1000
        nozzle = flow / self.NOZZLE_SPEED
        volume = tank.tank_volume / 1000 if tank is not None else flow * self.CHAMBER_SECONDS
        if tank is None or pipe not in tank.connections:
            volume += nozzle * self.CHAMBER_METRES
        side = volume ** (1 / 3)
        chamber = TankRect(side, side, side, 0, False)
        chamber.nozzle_m2 = nozzle
        for other in tank.connections if tank is not None else ():
            if other.input_connection is tank:
                chamber.connect_outlet(other)
            else:
                chamber.connect_inlet(other)
        return chamber

    def connect_input(self, node: TankRect | Atmosphere | Pipe):
        if not isinstance(node, Pipe):
            node.connect_outlet(self)
            return
        self._suction = self.input_connection = self._chamber(self._suction, node)
        self._suction.connect_inlet(node)

    def connect_output(self, node: TankRect | Atmosphere | Pipe):
        if not isinstance(node, Pipe):
            node.connect_inlet(self)
            return
        self._discharge = self.output_connection = self._chamber(self._discharge, node)
        self._discharge.connect_outlet(node)

    def get_pipes(self):
        """The pipes and valves connected directly to it."""
        return [pipe for tank in (self._suction, self._discharge)
                if tank is not None and tank in (self.input_connection, self.output_connection)
                for pipe in tank.connections]

    @property
    def speed(self):
        return self.prime_mover.GetSpeed(self.percent_load)

    def _shaft_watts(self, suction_pa, discharge_pa):
        """Power at rated speed."""
        ratio = max(discharge_pa / suction_pa, 1.0)
        return suction_pa * self.normal_flow_ls / 1000 * math.log(ratio) / self.EFFICIENCY

    def update_drive(self, delta: float):
        """Advance the motor, then move the air."""
        source, sink = self.input_connection, self.output_connection
        suction = source.pressure
        discharge = sink.pressure if sink is not None else suction

        motor_power = getattr(self.prime_mover, "rated_power", None)
        if motor_power:
            rated = self._shaft_watts(ATMOSPHERIC_PRESSURE_PA,
                                      ATMOSPHERIC_PRESSURE_PA + self.normal_pressure_pa)
            watts = self.UNLOADED_POWER * rated
            if self.loaded:
                watts = max(watts, self._shaft_watts(suction, discharge))
            self.percent_load = 100 * watts / motor_power
        self.prime_mover.update(delta, self.percent_load)

        self.gas_flow_kgs = 0.0
        if sink is None or not self.loaded or self.speed <= 0:
            return
        drawn_m3 = self.normal_flow_ls / 1000 * self.speed / self.prime_mover.rated_speed * delta
        kg = drawn_m3 * suction / (AIR_GAS_CONSTANT * source.temperature)
        if isinstance(source, Atmosphere):
            source.gas_mass -= kg
        elif not source.open_top:
            part = min(drawn_m3 / max(source._gas_volume_now(), 1e-9), 0.9)
            kg = source.air_mass * part
            source.air_mass -= kg
            source.steam_mass -= source.steam_mass * part
        # the aftercooler drains any moisture and leaves the air at the sink's temperature
        if isinstance(sink, Atmosphere):
            sink.gas_mass += kg
        elif not sink.open_top:
            sink.air_mass += kg
        self.gas_flow_kgs = kg / delta

class FluidRegistry:
    """The fluid items to simulate. Tanks are found through the pipes connected
    to them, and registering any pipe, valve or pump simulates its whole line."""

    def __init__(self):
        self._items: dict = {}  # a dict keeps registration order without duplicates

    def register(self, *items):
        _topology[0] += 1
        for item in items:
            if not isinstance(item, (TankRect, Atmosphere, Pipe, Compressor)):
                raise TypeError(f"Not a fluid item: {item!r}")
            self._items[item] = None

    def unregister(self, *items):
        _topology[0] += 1
        for item in items:
            self._items.pop(item, None)

    def get_line_ends(self):
        """The last pipe of every line that has a registered pipe."""
        ends = {}
        pipes = []
        for item in self._items:
            pipes += item.get_pipes() if isinstance(item, Compressor) else [item]
        for item in pipes:
            if isinstance(item, Pipe):
                while isinstance(item.output_connection, Pipe):
                    item = item.output_connection
                if item in ends:
                    continue
                ends[item] = None
                for pipe in item._line():  # operators can have lines of their own
                    if isinstance(getattr(pipe, "prime_mover", None), HydraulicOperator):
                        pipes += pipe.prime_mover.get_pipes()
        return list(ends)

# ---------------------------------------------------------------------------
# Compiled solver. It works on plain arrays; FluidNetwork moves data between
# these and the tank and pipe objects.
# ---------------------------------------------------------------------------
RECT, UPRIGHT, SIDEWAYS, AIR_SOURCE = 0, 1, 2, 3
# solver accuracy against speed
MAX_ITERATIONS = 20
MAX_CAREFUL_ITERATIONS = 60  # second try, only when the first doesn't converge
# looser than this and the leftover error shows up as pressures flickering every tick
PRESSURE_TOLERANCE = 1e-6
RESIDUAL_TOLERANCE = 1e-5
TEMPERATURE_TOLERANCE = 1e-4  # K
GOOD_ENOUGH = 100  # times those tolerances, accepted once it has stopped improving
NO_FLOW, WATER, GAS = 0, 1, 2
# columns of the tank array
KIND, OPEN, VOLUME, HEIGHT, PLAN, MASS, AIR, STEAM, TEMP, HEAT, FIXED_P = range(11)
# Columns of the line array. Every line has two rows, one carrying its water and
# one its gas, so both can move through the same pipe at once.
Z_IN, Z_OUT, CLOSED, SHUTOFF, DROOP, AREA_SUM, D_IN, D_OUT, CARRIES, ONE_WAY = range(10)

@njit(cache=True)
def _flash(volume, water, air, energy, guess, leaving=0.0):
    """Equilibrium of a closed space: (temperature, steam kg, pressure). leaving is the
    heat capacity (J/K) of whatever flowed out during the tick at the final temperature."""
    capacity = water * WATER_HEAT_CAPACITY + air * AIR_HEAT_CAPACITY + leaving
    if capacity > 0:  # a full space holds no steam, so temperature is direct
        t = min(max(energy / capacity + 273.15, MIN_TEMPERATURE_K), MAX_TEMPERATURE_K)
        liquid = water / saturated_water_density(t - 273.15)
        if liquid >= volume:
            return t, 0.0, gas_pressure(volume, liquid, air * AIR_GAS_CONSTANT * t)

    tolerance = 1e-10 * abs(energy) + 1e-6
    t = min(max(guess, MIN_TEMPERATURE_K), MAX_TEMPERATURE_K - 0.01)
    low, high = MIN_TEMPERATURE_K, MAX_TEMPERATURE_K
    previous, f_previous = t + 0.01, _energy_error(t + 0.01, volume, water, air, energy, leaving)
    for _ in range(60):
        f = _energy_error(t, volume, water, air, energy, leaving)
        if abs(f) <= tolerance:
            break
        if f > 0:
            high = min(high, t)
        else:
            low = max(low, t)
        if high - low < 1e-9:
            break
        new = 0.5 * (low + high) if f == f_previous else t - f * (t - previous) / (f - f_previous)
        if not low <= new <= high:  # secant left the bracket, so halve it
            new = 0.5 * (low + high)
        previous, f_previous, t = t, f, new
    steam = _steam_at(t, volume, water)
    nrt = (air * AIR_GAS_CONSTANT + steam * STEAM_GAS_CONSTANT) * t
    liquid = (water - steam) / saturated_water_density(t - 273.15)
    return t, steam, gas_pressure(volume, liquid, nrt)

@njit(cache=True)
def _steam_at(t, volume, water):
    density = saturated_water_density(t - 273.15)
    space = volume - water / density
    if space <= 0:
        return 0.0
    pressure = saturation_pressure(t)
    space /= max(1 - pressure / (STEAM_GAS_CONSTANT * t * density), 0.05)
    return min(pressure * min(space, volume) / (STEAM_GAS_CONSTANT * t), water)

@njit(cache=True)
def _energy_error(t, volume, water, air, energy, leaving):
    steam = _steam_at(t, volume, water)
    return ((water - steam) * water_energy(t) + steam * steam_energy(t)
            + air * air_energy(t) + leaving * (t - 273.15) - energy)

@njit(cache=True)
def _volume_below(tank, z):
    """Volume of the tank below height z."""
    h = min(max(z, 0.0), tank[HEIGHT])
    if tank[KIND] == SIDEWAYS:  # PLAN holds the length
        r = tank[HEIGHT] / 2
        area = r * r * math.acos(max(min((r - h) / r, 1.0), -1.0))
        return (area - (r - h) * math.sqrt(max(2 * r * h - h * h, 0.0))) * tank[PLAN]
    if tank[KIND] == RECT:
        h = z
    return h * tank[PLAN]

@njit(cache=True)
def _port_bottom(tank, z, diameter):
    """Lowest point of a port's opening. The opening is one pipe diameter tall and
    is kept inside the tank, so a port at the very top hangs down from the roof."""
    return max(min(z, tank[HEIGHT] - diameter), 0.0)

@njit(cache=True)
def _level(tank, liquid):
    if tank[KIND] != SIDEWAYS:
        return liquid / tank[VOLUME] * tank[HEIGHT]
    low, high = 0.0, tank[HEIGHT]
    for _ in range(40):
        mid = (low + high) / 2
        if _volume_below(tank, mid) < liquid:
            low = mid
        else:
            high = mid
    return (low + high) / 2

@njit(cache=True)
def _water_flow(drive, rho, resistance):
    """kg/s and its slope against the driving pressure. Linear close to zero,
    where the square root's slope would otherwise be infinite."""
    if drive < 500.0:
        slope = rho / math.sqrt(resistance * 500.0)
        return slope * drive, slope
    q = rho * math.sqrt(drive / resistance)
    return q, q / (2 * drive)

@njit(cache=True)
def _orifice(p_up, p_down, r_gas, temperature, area):
    k = AIR_HEAT_RATIO
    r = max(p_down / p_up, (2 / (k + 1)) ** (k / (k - 1)))  # choked below this
    return area * math.sqrt(max(2 * k / (k - 1) * p_up * p_up / (r_gas * temperature)
                                * (r ** (2 / k) - r ** ((k + 1) / k)), 0.0))

@njit(cache=True)
def _gas_flow(p_up, p_down, r_gas, temperature, area):
    """kg/s and its slopes against the upstream and downstream pressures."""
    small = 0.005 * p_up
    if p_up - p_down < small:  # linear close to equal pressures
        slope = _orifice(p_up, p_up - small, r_gas, temperature, area) / small
        return slope * (p_up - p_down), slope, -slope
    q = _orifice(p_up, p_down, r_gas, temperature, area)
    h = 1e-6 * p_up
    d_up = (_orifice(p_up + h, p_down, r_gas, temperature, area) - q) / h
    d_down = (_orifice(p_up, p_down + h, r_gas, temperature, area) - q) / h
    return q, d_up, d_down

@njit(cache=True)
def _lines(dt, lines, ends, pressure, info, phase, rate, d_in, d_out, careful):
    """Flow of every line at the given tank pressures. careful uses the slope of a
    straight line to zero flow, which is steeper, so a step can't overshoot the point
    where a line stops flowing."""
    for i in range(lines.shape[0]):
        phase[i], rate[i], d_in[i], d_out[i] = NO_FLOW, 0.0, 0.0, 0.0
        line = lines[i]
        if line[CLOSED]:
            continue
        a, b = ends[i, 0], ends[i, 1]
        p_in = pressure[a] + info[i, 0]
        p_out = pressure[b] + info[i, 1]
        wet_in, wet_out = info[i, 2], info[i, 3]  # fraction of each port under water
        one_way = line[ONE_WAY] > 0
        if line[CARRIES] == WATER:
            drive = p_in - p_out + info[i, 4] + line[SHUTOFF]
            if wet_in > 0 and drive > 0:
                resistance = info[i, 5] / 2 * line[AREA_SUM] / wet_in ** 2 + line[DROOP]
                q, slope = _water_flow(drive, info[i, 5], resistance)
                if careful:
                    slope = q / drive
                if q * dt > info[i, 11]:  # running dry: only what is there
                    q, slope = info[i, 11] / dt, 0.0
                phase[i], rate[i], d_in[i], d_out[i] = WATER, q, slope, -slope
            elif wet_out > 0 and drive < 0 and not one_way:
                resistance = info[i, 6] / 2 * line[AREA_SUM] / wet_out ** 2 + line[DROOP]
                q, slope = _water_flow(-drive, info[i, 6], resistance)
                if careful:
                    slope = q / -drive
                if q * dt > info[i, 12]:
                    q, slope = info[i, 12] / dt, 0.0
                phase[i], rate[i], d_in[i], d_out[i] = WATER, -q, slope, -slope
            continue
        # gas gets whatever part of the opening the water leaves free
        area = line[AREA_SUM] ** -0.5
        if wet_in < 1 and p_in > p_out:
            q, up, down = _gas_flow(p_in, p_out, info[i, 7], info[i, 9], area * (1 - wet_in))
            if careful:
                up = q / (p_in - p_out)
                down = -up
            phase[i], rate[i], d_in[i], d_out[i] = GAS, q, up, down
        elif wet_out < 1 and p_out > p_in and not one_way:
            q, up, down = _gas_flow(p_out, p_in, info[i, 8], info[i, 10], area * (1 - wet_out))
            if careful:
                up = q / (p_out - p_in)
                down = -up
            phase[i], rate[i], d_in[i], d_out[i] = GAS, -q, -down, -up

@njit(cache=True)
def _carried(tank, phase, mass, t):
    """(water kg, air kg, joules) taken by mass kg leaving a tank that is at t kelvin."""
    if phase == WATER:
        return mass, 0.0, mass * water_energy(t)
    total = tank[AIR] + tank[STEAM]
    if tank[OPEN]:
        steam = 0.0
    elif total <= 0:
        steam = mass
    else:  # anything beyond the air present is freshly flashed steam
        steam = mass - min(mass * tank[AIR] / total, tank[AIR])
    air = mass - steam
    return steam, air, steam * steam_energy(t) + air * air_energy(t)

@njit(cache=True)
def _residual(tanks, ends, nodes, node_of, pressure, dt, phase, rate, guess, contents, residual,
              temps):
    """Trial pressure minus the pressure each closed tank would end up at. What leaves a
    closed tank does so at its final temperature. Otherwise a small tank that changes its
    contents within one tick overshoots, and flickers from tick to tick."""
    contents[:] = 0.0
    for i in range(rate.shape[0]):
        if phase[i] == NO_FLOW:
            continue
        source, sink = ends[i, 0], ends[i, 1]
        if rate[i] < 0:
            source, sink = sink, source
        water, air, energy = _carried(tanks[source], phase[i], abs(rate[i]) * dt, temps[source])
        n = node_of[sink]
        if n >= 0:
            contents[n, 0] += water
            contents[n, 1] += air
            contents[n, 2] += energy
        n = node_of[source]
        if n >= 0:
            contents[n, 0] -= water
            contents[n, 1] -= air
            if phase[i] == WATER:
                contents[n, 3] += water * WATER_HEAT_CAPACITY
            else:
                contents[n, 2] -= water * LATENT_HEAT_0C
                contents[n, 3] += water * STEAM_HEAT_CAPACITY + air * AIR_HEAT_CAPACITY
    for n in range(nodes.shape[0]):
        tank = tanks[nodes[n]]
        contents[n, 0] = max(contents[n, 0] + tank[MASS] + tank[STEAM], 0.0)
        contents[n, 1] = max(contents[n, 1] + tank[AIR], 0.0)
        contents[n, 2] += (tank[MASS] * water_energy(tank[TEMP]) + tank[STEAM] * steam_energy(tank[TEMP])
                           + tank[AIR] * air_energy(tank[TEMP]) + tank[HEAT] * dt)
        guess[n], _, p = _flash(tank[VOLUME], contents[n, 0], contents[n, 1], contents[n, 2], guess[n],
                               contents[n, 3])
        residual[n] = pressure[nodes[n]] - p

@njit(cache=True)
def _merit(residual, scale):
    total = 0.0
    for n in range(residual.shape[0]):
        total += (residual[n] / scale[n]) ** 2
    return total

@njit(cache=True)
def _solve_step(dt, tanks, lines, ends, nodes, node_of, line_slots, diag, elim_ptr, elim_nodes,
                elim_lower, elim_upper, elim_target, target_ptr, slots, pressure, info,
                phase, rate):
    """Newton's method on all closed tank pressures at once."""
    n_nodes, n_lines = nodes.shape[0], lines.shape[0]
    d_in, d_out = np.zeros(n_lines), np.zeros(n_lines)
    guess = np.array([tanks[t, TEMP] for t in nodes])
    contents = np.zeros((n_nodes, 4))  # water kg, air kg, joules, J/K leaving
    temps = tanks[:, TEMP].copy()  # what each tank's outflow is at
    residual, scale = np.zeros(n_nodes), np.ones(n_nodes)
    comp = np.zeros((n_nodes, 3))  # pressure change per kg water, kg air, joule
    matrix = np.zeros(slots)

    _lines(dt, lines, ends, pressure, info, phase, rate, d_in, d_out, False)
    if n_nodes == 0:
        return guess, temps
    _residual(tanks, ends, nodes, node_of, pressure, dt, phase, rate, guess, contents, residual, temps)

    start = pressure.copy()
    careful = close = False
    last_error, stalled = 1e300, 0
    for iteration in range(MAX_ITERATIONS + MAX_CAREFUL_ITERATIONS):
        if iteration == MAX_ITERATIONS and close:
            break
        if iteration == MAX_ITERATIONS:  # didn't converge, so start over more carefully
            careful = True
            pressure[:] = start
            for n in range(n_nodes):
                guess[n] = temps[nodes[n]] = tanks[nodes[n], TEMP]
            _lines(dt, lines, ends, pressure, info, phase, rate, d_in, d_out, careful)
            _residual(tanks, ends, nodes, node_of, pressure, dt, phase, rate, guess, contents, residual, temps)
        for n in range(n_nodes):
            volume = tanks[nodes[n], VOLUME]
            water, air, energy = contents[n, 0], contents[n, 1], contents[n, 2]
            base = pressure[nodes[n]] - residual[n]
            for k, size in ((0, 1e-3 * volume), (1, 1e-5 * volume), (2, 400.0 * volume)):
                t, _s, p = _flash(volume, water + (size if k == 0 else 0.0),
                                  air + (size if k == 1 else 0.0),
                                  energy + (size if k == 2 else 0.0), guess[n], contents[n, 3])
                comp[n, k] = (p - base) / size

        matrix[:] = 0.0
        for n in range(n_nodes):
            matrix[diag[n]] = 1.0
        for i in range(n_lines):
            if phase[i] == NO_FLOW:
                continue
            forward = rate[i] >= 0
            source = ends[i, 0] if forward else ends[i, 1]
            sink = ends[i, 1] if forward else ends[i, 0]
            water, air, energy = _carried(tanks[source], phase[i], 1.0, temps[source])
            sign_q = 1.0 if forward else -1.0
            d_source = sign_q * (d_in[i] if forward else d_out[i]) * dt
            d_sink = sign_q * (d_out[i] if forward else d_in[i]) * dt
            for tank, sign, row_is_in in ((source, -1.0, forward), (sink, 1.0, not forward)):
                n = node_of[tank]
                if n < 0:
                    continue
                per_kg = comp[n, 0] * water + comp[n, 1] * air + comp[n, 2] * energy
                row = 0 if row_is_in else 1
                # residual = P - P(state), so subtract the response
                source_col = 0 if forward else 1
                slot = line_slots[i, row * 2 + source_col]
                if slot >= 0:
                    matrix[slot] -= sign * per_kg * d_source
                slot = line_slots[i, row * 2 + 1 - source_col]
                if slot >= 0:
                    matrix[slot] -= sign * per_kg * d_sink

        for n in range(n_nodes):
            matrix[diag[n]] = max(matrix[diag[n]], 0.1)
            scale[n] = matrix[diag[n]]
        old_merit = _merit(residual, scale)

        # sparse elimination in a fixed order chosen when the network was built
        step = residual.copy()
        for k in range(n_nodes):
            pivot = matrix[diag[k]]
            if abs(pivot) < 1e-12:
                pivot = 1.0
            for a in range(elim_ptr[k], elim_ptr[k + 1]):
                factor = matrix[elim_lower[a]] / pivot
                step[elim_nodes[a]] -= factor * step[k]
                offset = target_ptr[a]
                for b in range(elim_ptr[k], elim_ptr[k + 1]):
                    matrix[elim_target[offset + b - elim_ptr[k]]] -= factor * matrix[elim_upper[b]]
        # nodes are numbered in elimination order
        for k in range(n_nodes - 1, -1, -1):
            for a in range(elim_ptr[k], elim_ptr[k + 1]):
                step[k] -= matrix[elim_upper[a]] * step[elim_nodes[a]]
            step[k] /= matrix[diag[k]] if abs(matrix[diag[k]]) >= 1e-12 else 1.0

        small = True
        for n in range(n_nodes):
            if abs(step[n]) > PRESSURE_TOLERANCE * pressure[nodes[n]]:
                small = False
        base_p = np.array([pressure[t] for t in nodes])
        length = 1.0
        for attempt in range(14 if careful else 5):  # shorten the step until things improve
            for n in range(n_nodes):
                pressure[nodes[n]] = min(max(base_p[n] - length * step[n], MIN_PRESSURE_PA), 1e10)
            _lines(dt, lines, ends, pressure, info, phase, rate, d_in, d_out, careful)
            _residual(tanks, ends, nodes, node_of, pressure, dt, phase, rate, guess, contents, residual, temps)
            if small or _merit(residual, scale) < old_merit:
                break
            length *= 0.35
        # a stiff tank can be far off even after a tiny step
        for n in range(n_nodes):
            if abs(residual[n]) > RESIDUAL_TOLERANCE * pressure[nodes[n]]:
                small = False
        close, error = True, 0.0
        for n in range(n_nodes):
            off = max(abs(step[n]) * length / PRESSURE_TOLERANCE,
                      abs(residual[n]) / RESIDUAL_TOLERANCE) / pressure[nodes[n]]
            error = max(error, off)
        if error > GOOD_ENOUGH:
            close = False
        stalled = stalled + 1 if error > 0.5 * last_error else 0
        last_error = min(error, last_error)
        if close and stalled >= 3 and iteration >= 12:
            break
        settled = True
        for n in range(n_nodes):
            if abs(guess[n] - temps[nodes[n]]) > TEMPERATURE_TOLERANCE:
                settled = False
            temps[nodes[n]] = guess[n]
        if small and settled:
            break
    return guess, temps

@njit(cache=True)
def _step(dt, tanks, lines, ends, nodes, node_of, line_slots, diag, elim_ptr, elim_nodes,
          elim_lower, elim_upper, elim_target, target_ptr, slots,
          phase, moved, steam_rate):
    """Advance the whole network by dt seconds, updating tanks in place."""
    n_tanks, n_lines = tanks.shape[0], lines.shape[0]
    pressure, level, density = np.zeros(n_tanks), np.zeros(n_tanks), np.zeros(n_tanks)
    for t in range(n_tanks):
        tank = tanks[t]
        if tank[KIND] == AIR_SOURCE:
            pressure[t], density[t] = tank[FIXED_P], 1000.0
            continue
        density[t] = saturated_water_density(tank[TEMP] - 273.15)
        level[t] = _level(tank, tank[MASS] / density[t])
        if tank[OPEN]:
            pressure[t] = ATMOSPHERIC_PRESSURE_PA
        else:
            gas = (tank[AIR] * AIR_GAS_CONSTANT + tank[STEAM] * STEAM_GAS_CONSTANT) * tank[TEMP]
            pressure[t] = gas_pressure(tank[VOLUME], tank[MASS] / density[t], gas)

    # everything about a line that stays fixed during the tick
    info = np.zeros((n_lines, 13))
    # lines drawing from the same tank share its water
    drawing = np.zeros(n_tanks)
    for i in range(n_lines):
        if not lines[i, CLOSED] and lines[i, CARRIES] == WATER:
            drawing[ends[i, 0]] += 1
            if lines[i, ONE_WAY] <= 0:
                drawing[ends[i, 1]] += 1
    for i in range(n_lines):
        for side in range(2):
            t = ends[i, side]
            tank = tanks[t]
            z = lines[i, Z_IN + side]
            if tank[KIND] != AIR_SOURCE:
                depth = level[t] if tank[OPEN] else min(level[t], tank[HEIGHT])
                diameter = min(lines[i, D_IN + side], tank[HEIGHT])
                bottom = _port_bottom(tank, z, diameter)
                # water feels the depth at the port, gas only what covers its top
                top = z if lines[i, CARRIES] == WATER else bottom + diameter
                info[i, side] = density[t] * GRAVITY * max(depth - top, 0.0)
                above = tank[MASS] - _volume_below(tank, bottom) * density[t]
                if above > 1e-6:
                    info[i, 2 + side] = min(max((depth - bottom) / diameter, 0.0), 1.0)
                # a full closed tank pushes water out of any port, even a top one
                if not tank[OPEN] and level[t] >= 0.999 * tank[HEIGHT]:
                    above = tank[MASS] if info[i, 2 + side] > 0 else 0.0
                info[i, 11 + side] = max(above, 0.0) / max(drawing[t], 1.0)
            gas = tank[AIR] + tank[STEAM]
            info[i, 7 + side] = AIR_GAS_CONSTANT if gas <= 0 or tank[KIND] == AIR_SOURCE else (
                (tank[AIR] * AIR_GAS_CONSTANT + tank[STEAM] * STEAM_GAS_CONSTANT) / gas)
            info[i, 9 + side] = tank[TEMP]
        a, b = ends[i, 0], ends[i, 1]
        rho = density[a] if tanks[a, KIND] != AIR_SOURCE else density[b]
        info[i, 4] = rho * GRAVITY * (lines[i, Z_IN] - lines[i, Z_OUT])
        info[i, 5] = density[a] if tanks[a, KIND] != AIR_SOURCE else rho
        info[i, 6] = density[b] if tanks[b, KIND] != AIR_SOURCE else rho

    rate = np.zeros(n_lines)
    guess, temps = _solve_step(dt, tanks, lines, ends, nodes, node_of, line_slots, diag, elim_ptr,
                        elim_nodes, elim_lower, elim_upper, elim_target, target_ptr, slots,
                        pressure, info, phase, rate)
    for i in range(n_lines):
        moved[i] = abs(rate[i]) * dt

    # no tank can give out more than it has plus what is coming in
    out, incoming, stock = np.zeros((n_tanks, 2)), np.zeros((n_tanks, 2)), np.zeros((n_tanks, 2))
    for _ in range(3):
        out[:], incoming[:], stock[:] = 0.0, 0.0, 0.0
        for i in range(n_lines):
            if phase[i] == NO_FLOW:
                continue
            side = 0 if rate[i] > 0 else 1
            source, sink, kind = ends[i, side], ends[i, 1 - side], phase[i] - 1
            out[source, kind] += moved[i]
            incoming[sink, kind] += moved[i]
            tank = tanks[source]
            if kind == 0:
                bottom = _port_bottom(tank, lines[i, Z_IN + side], lines[i, D_IN + side])
                above = tank[MASS] - _volume_below(tank, bottom) * density[source]
                stock[source, 0] = max(stock[source, 0], above)
            else:  # water can flash to replace gas
                stock[source, 1] = tank[AIR] + tank[STEAM] + tank[MASS]
        for i in range(n_lines):
            if phase[i] == NO_FLOW:
                continue
            source, kind = ends[i, 0 if rate[i] > 0 else 1], phase[i] - 1
            tank = tanks[source]
            if tank[KIND] == AIR_SOURCE or (kind == 1 and tank[OPEN]):
                continue
            # a full closed tank is limited by its pressure, not a water level
            if kind == 0 and not tank[OPEN] and level[source] >= 0.999 * tank[HEIGHT]:
                continue
            available = stock[source, kind] + incoming[source, kind]
            if out[source, kind] > available:
                moved[i] *= available / out[source, kind]

    for _ in range(8):
        taken, given = np.zeros(n_tanks), np.zeros(n_tanks)
        for i in range(n_lines):
            if phase[i] != NO_FLOW:
                side = 0 if rate[i] > 0 else 1
                water, _a, _e = _carried(tanks[ends[i, side]], phase[i], moved[i], temps[ends[i, side]])
                taken[ends[i, side]] += water
                given[ends[i, 1 - side]] += water
        over = False
        for i in range(n_lines):
            if phase[i] == NO_FLOW:
                continue
            source = ends[i, 0 if rate[i] > 0 else 1]
            if tanks[source, KIND] == AIR_SOURCE:
                continue
            available = tanks[source, MASS] + tanks[source, STEAM] + given[source]
            if taken[source] > available * (1 + 1e-12) + 1e-12:
                moved[i] *= available / taken[source]
                over = True
        if not over:
            break

    change = np.zeros((n_tanks, 3))
    steam_in = np.zeros(n_tanks)
    for i in range(n_lines):
        if phase[i] == NO_FLOW:
            continue
        side = 0 if rate[i] > 0 else 1
        source, sink = ends[i, side], ends[i, 1 - side]
        water, air, energy = _carried(tanks[source], phase[i], moved[i], temps[source])
        change[source, 0] -= water
        change[source, 1] -= air
        change[source, 2] -= energy
        # steam only condenses in an open tank where its port is under water
        kept = 1.0
        if phase[i] == GAS and tanks[sink, OPEN] and tanks[sink, KIND] != AIR_SOURCE:
            kept = info[i, 3 - side]
        change[sink, 0] += water * kept
        change[sink, 1] += air * kept
        change[sink, 2] += energy * kept
        if phase[i] == GAS:
            steam_in[source] -= water
            steam_in[sink] += water
        moved[i] = moved[i] if side == 0 else -moved[i]

    for t in range(n_tanks):
        tank = tanks[t]
        water, air, energy = change[t, 0], change[t, 1], change[t, 2]
        steam_rate[t] = 0.0
        if tank[KIND] == AIR_SOURCE:
            tank[MASS] += water
            tank[AIR] += air
        elif tank[OPEN]:
            mass = max(tank[MASS] + water, 0.0)
            if mass <= 1e-9:
                tank[MASS] = mass
                continue
            total = tank[MASS] * water_energy(tank[TEMP]) + energy + tank[HEAT] * dt
            temperature = total / (mass * WATER_HEAT_CAPACITY) + 273.15
            boiled = 0.0
            if temperature > BOILING_POINT_K:
                surplus = (temperature - BOILING_POINT_K) * mass * WATER_HEAT_CAPACITY
                boiled = min(surplus / (steam_energy(BOILING_POINT_K)
                                        - water_energy(BOILING_POINT_K)), mass)
                temperature = BOILING_POINT_K
            tank[MASS] = mass - boiled
            tank[TEMP] = max(temperature, MIN_TEMPERATURE_K)
            steam_rate[t] = boiled / dt
        else:
            total_water = max(tank[MASS] + tank[STEAM] + water, 0.0)
            total_air = max(tank[AIR] + air, 0.0)
            total_energy = (tank[MASS] * water_energy(tank[TEMP]) + tank[STEAM] * steam_energy(tank[TEMP])
                            + tank[AIR] * air_energy(tank[TEMP]) + energy + tank[HEAT] * dt)
            n = node_of[t]
            temperature, steam, _p = _flash(tank[VOLUME], total_water, total_air, total_energy, guess[n])
            steam_rate[t] = (steam - tank[STEAM] - steam_in[t]) / dt
            tank[TEMP], tank[STEAM], tank[AIR] = temperature, steam, total_air
            tank[MASS] = total_water - steam

class FluidNetwork:
    """A registry's items laid out as arrays. Rebuilt when connections change."""

    def __init__(self, registry):
        ends = [p for p in registry.get_line_ends()
                if isinstance(p.output_connection, (TankRect, Atmosphere))
                and isinstance(p.get_ultimate_input(), (TankRect, Atmosphere))]
        self.lines = [p._line() for p in ends]
        self.nozzles = [sum(1 / t.nozzle_m2 ** 2 for t in (p.get_ultimate_input(), p.output_connection)
                            if isinstance(t, TankRect) and t.nozzle_m2) for p in ends]
        tanks = [t for p in ends for t in (p.get_ultimate_input(), p.output_connection)]
        tanks += [t for t in registry._items if isinstance(t, (TankRect, Atmosphere))]
        self.tanks = list(dict.fromkeys(tanks))
        index = {t: i for i, t in enumerate(self.tanks)}
        self.pumps = [p for line in self.lines for p in line if isinstance(p, Pump)]
        self.compressors = [c for c in registry._items if isinstance(c, Compressor)]
        self.actuators = [p for line in self.lines for p in line
                          if isinstance(p, ReliefValve)
                          or isinstance(p, Valve) and p.prime_mover is not None]

        # fixed tank data
        self.tank_data = np.zeros((len(self.tanks), 11))
        for row, tank in zip(self.tank_data, self.tanks):
            if isinstance(tank, Atmosphere):
                row[KIND], row[OPEN] = AIR_SOURCE, 1
                continue
            row[OPEN], row[VOLUME], row[HEIGHT] = tank.open_top, tank.tank_volume / 1000, tank.height if not isinstance(tank, Header) else tank.diameter
            if isinstance(tank, Header):
                row[KIND], row[PLAN] = SIDEWAYS, tank.length
            elif isinstance(tank, TankCylinder):
                row[KIND], row[PLAN] = UPRIGHT, math.pi * (tank.diameter / 2) ** 2
            else:
                row[KIND], row[PLAN] = RECT, tank.length * tank.width

        # rows 2i and 2i + 1 are the water and gas in line i
        self.line_data = np.zeros((2 * len(ends), 10))
        self.line_ends = np.zeros((2 * len(ends), 2), np.int64)
        for i, pipe in enumerate(ends):
            source, sink = pipe.get_ultimate_input(), pipe.output_connection
            first = self.lines[i][-1]
            rows = slice(2 * i, 2 * i + 2)
            self.line_ends[rows] = index[source], index[sink]
            self.line_data[rows, Z_IN] = source.get_port_level(first)
            self.line_data[rows, Z_OUT] = sink.get_port_level(pipe)
            self.line_data[rows, D_IN] = first.diameter
            self.line_data[rows, D_OUT] = pipe.diameter
            self.line_data[rows, CARRIES] = WATER, GAS
        self._order_nodes()
        self.phase = np.zeros(2 * len(ends), np.int64)
        self.moved = np.zeros(2 * len(ends))
        self.steam_rate = np.zeros(len(self.tanks))

    def _order_nodes(self):
        """Number the closed tanks in an order that keeps the matrix sparse, and
        record the elimination steps (minimum degree ordering)."""
        closed = [i for i, t in enumerate(self.tanks) if not t.open_top]
        links = {i: set() for i in closed}
        for a, b in self.line_ends.tolist():
            if a != b and a in links and b in links:
                links[a].add(b)
                links[b].add(a)
        heap = [(len(v), i) for i, v in links.items()]
        heapq.heapify(heap)
        order, later, done = [], [], set()
        while heap:
            degree, i = heapq.heappop(heap)
            if i in done or degree != len(links[i]):
                continue
            done.add(i)
            neighbours = list(links[i])
            order.append(i)
            later.append(neighbours)
            for j in neighbours:
                links[j].discard(i)
                links[j].update(k for k in neighbours if k != j)
                heapq.heappush(heap, (len(links[j]), j))

        self.nodes = np.array(order, np.int64)
        number = {tank: n for n, tank in enumerate(order)}
        self.node_of = np.full(len(self.tanks), -1, np.int64)
        for tank, n in number.items():
            self.node_of[tank] = n

        slots = {}
        def slot(a, b):
            return slots.setdefault((a, b), len(slots))
        self.diag = np.array([slot(n, n) for n in range(len(order))], np.int64)
        ptr, elim_nodes, lower, upper, target, target_ptr = [0], [], [], [], [], []
        for k, neighbours in enumerate(later):
            columns = [number[j] for j in neighbours]
            for i in columns:
                elim_nodes.append(i)
                lower.append(slot(i, k))
                upper.append(slot(k, i))
                target_ptr.append(len(target))
                target += [slot(i, j) for j in columns]
            ptr.append(len(elim_nodes))
        self.line_slots = np.full((len(self.line_ends), 4), -1, np.int64)
        for row, (a, b) in enumerate(self.line_ends.tolist()):
            ends = (self.node_of[a], self.node_of[b])
            for r in range(2):
                for c in range(2):
                    if ends[r] >= 0 and ends[c] >= 0:
                        self.line_slots[row, r * 2 + c] = slot(ends[r], ends[c])
        as_array = lambda v: np.array(v, np.int64)
        self.elimination = (as_array(ptr), as_array(elim_nodes), as_array(lower),
                            as_array(upper), as_array(target), as_array(target_ptr))
        self.slots = len(slots)

    def step(self, delta: float):
        for row, tank in zip(self.tank_data, self.tanks):
            if isinstance(tank, Atmosphere):
                row[MASS], row[AIR], row[TEMP], row[FIXED_P] = tank.mass, tank.gas_mass, tank.temperature, tank.pressure
            else:
                row[MASS], row[AIR], row[STEAM] = tank.mass, tank.air_mass, tank.steam_mass
                row[TEMP], row[HEAT] = tank.temperature, tank.heat_input_w
        for i, line in enumerate(self.lines):
            closed, shutoff, droop, area_sum = 0, 0.0, 0.0, self.nozzles[i]
            for pipe in line:
                area = pipe.flow_area()
                if area <= 0:
                    closed = 1
                    break
                area_sum += 1 / (area * area)
                head, slope = pipe.head_curve()
                shutoff += head
                droop += slope
            self.line_data[2 * i:2 * i + 2, CLOSED:AREA_SUM + 1] = closed, shutoff, droop, area_sum
            # turning pumps have check valves
            self.line_data[2 * i:2 * i + 2, ONE_WAY] = shutoff > 0 or any(p.one_way for p in line)

        _step(delta, self.tank_data, self.line_data, self.line_ends, self.nodes, self.node_of,
              self.line_slots, self.diag, *self.elimination, self.slots,
              self.phase, self.moved, self.steam_rate)

        for row, tank, boil in zip(self.tank_data.tolist(), self.tanks, self.steam_rate.tolist()):
            if isinstance(tank, Atmosphere):
                tank.mass, tank.gas_mass = row[MASS], row[AIR]
                continue
            tank.mass, tank.air_mass, tank.steam_mass = row[MASS], row[AIR], row[STEAM]
            tank.temperature = row[TEMP]
            if isinstance(tank, BoilerTank):
                tank.steam_rate_kgs = boil
        ends, phases, moved = self.line_ends.tolist(), self.phase.tolist(), self.moved.tolist()
        for i, line in enumerate(self.lines):
            water = gas = gas_m3s = 0.0
            if phases[2 * i] == WATER:
                source = self.tanks[ends[2 * i][0 if moved[2 * i] >= 0 else 1]]
                temperature = source.temperature if isinstance(source, TankRect) else 293.15
                water = moved[2 * i] / saturated_water_density(temperature - 273.15) / delta
            if phases[2 * i + 1] == GAS:
                gas = moved[2 * i + 1] / delta
                if water:
                    source = self.tanks[ends[2 * i][0 if gas >= 0 else 1]]
                    gas_m3s = gas * source.gas_constant * source.temperature / source.pressure
            # both flows are reported; phase names whichever takes up more of the pipe
            name = None
            if phases[2 * i] == WATER and (phases[2 * i + 1] != GAS or abs(water) >= abs(gas_m3s)):
                name = "water"
            elif phases[2 * i + 1] == GAS:
                name = "gas"
            for pipe in line:
                pipe.phase, pipe.flow_m3s, pipe.gas_flow_kgs = name, water, gas

def warm_up():
    """Compile the solver now so the first real tick isn't delayed."""
    a = TankCylinder(1, 1, 100, True)
    b = Header(0.5, 1, 0, False)
    pipe = Pipe(0.1)
    a.connect_outlet(pipe)
    b.connect_inlet(pipe)
    registry = FluidRegistry()
    registry.register(pipe)
    FluidNetwork(registry).step(1 / 30)

class Fluid(SimulationModule):
    slow_tick_ms = 10.0  # log ticks slower than this; None turns logging off

    def __init__(self):
        super().__init__()

        self._data = SimulationModuleData()

        self._data.REGISTRY = FluidRegistry()
        self._network = None
        self._built_for = -1
        warm_up()

    def OnModulesLoaded(self, world):
        super().OnModulesLoaded(world)

    def OnRegister(self,world:SimulationContext) -> None:

        world.SimulationStateRegistry.SetState("Fluid",self._data)

    def OnTick(self,world:SimulationContext,ctx:TickContext) -> None:
        delta = ctx.Delta  # seconds
        if delta > 0:
            started = time.perf_counter()
            if self._built_for != _topology[0]:
                self._network = FluidNetwork(self._data.REGISTRY)
                self._built_for = _topology[0]
            network = self._network
            for pipe in network.pumps + network.compressors + network.actuators:
                pipe.update_drive(delta)
            network.step(delta)
            elapsed = (time.perf_counter() - started) * 1000
            if self.slow_tick_ms is not None and elapsed > self.slow_tick_ms:
                self._log_slow_tick(elapsed, delta, [line[0] for line in network.lines])

    def _log_slow_tick(self, elapsed, delta, ends):
        print(f"[fluid] slow tick: {elapsed:.1f} ms, delta {delta:.3f} s, {len(ends)} lines")
        for end in ends:
            source, sink = end.get_ultimate_input(), end.output_connection
            tanks = " -> ".join(
                f"{type(t).__name__}({t.mass:.1f} kg, {t.pressure / 1000:.0f} kPa, "
                f"{'open' if t.open_top else 'closed'})" for t in (source, sink))
            valves = [round(p.percent_open) for p in end._line() if isinstance(p, Valve)]
            print(f"[fluid]   {tanks}, {end.phase}, valves {valves}")