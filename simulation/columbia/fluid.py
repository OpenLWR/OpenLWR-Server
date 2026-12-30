from __future__ import annotations
import math
from functools import lru_cache
from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from simulation.columbia.electrical.electrical_ac import ElectricalLoad

ATMOSPHERIC_PRESSURE_PA = 101325.0   # absolute
ATMOSPHERIC_PRESSURE_PSI = 14.696
GRAVITY = 9.80665
AIR_GAS_CONSTANT = 287.05          # J/(kg K)
AIR_HEAT_RATIO = 1.4
WATER_BULK_MODULUS = 2.2e9         # Pa
MIN_PRESSURE_PA = 2339.0           # roughly water vapour pressure at 20 °C

#hello google ai thanks for this function
@lru_cache(maxsize=4096)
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

class TankRect:
    _trial_pressure = None  # set only while _simulate() is solving
    _frozen_level = None

    def __init__(self, length: float, width: float, height: float, initial_mass: float,
                 open_top: bool, initial_gas_mass: float = None, temperature_k: float = 293.15):
        self.length = length
        self.width = width
        self.height = height
        self.mass = initial_mass                 # kg
        self.open_top = open_top
        self._initial_gas_mass = initial_gas_mass  # kg of air; None = start at atmospheric
        self.temperature = temperature_k
        self.tank_volume = length * width * height * 1000  # litres
        self.connections: dict = {}
        self._charge_gas()

    def _gas_volume_now(self):  # m^3
        return max(self.tank_volume / 1000 - self.mass / self.get_density_m3(), 0)

    def _charge_gas(self):
        if self._initial_gas_mass is not None:
            self.gas_mass = self._initial_gas_mass
        else:
            self.set_pressure(ATMOSPHERIC_PRESSURE_PA)

    def set_pressure(self, pressure_pa: float):
        """Add or vent air until the gas space is at pressure_pa (absolute).
        Has no effect on a tank that is completely full."""
        self.gas_mass = pressure_pa * self._gas_volume_now() / (AIR_GAS_CONSTANT * self.temperature)

    @property
    def pressure(self):
        """Pressure above the liquid, Pa absolute."""
        if self._trial_pressure is not None and not self.open_top:
            return self._trial_pressure
        if self.open_top:
            return ATMOSPHERIC_PRESSURE_PA
        volume = self.tank_volume / 1000
        liquid = self.mass / self.get_density_m3()
        gas = self.gas_mass * AIR_GAS_CONSTANT * self.temperature

        # Solve volume = liquid/(1 + (p - atm)/bulk) + gas/p for p
        if volume > liquid:
            p = gas / (volume - liquid)
            if p <= ATMOSPHERIC_PRESSURE_PA:  # water isn't squeezed below atmospheric
                return max(p, MIN_PRESSURE_PA)
        c = 1 / WATER_BULK_MODULUS
        a0 = 1 - ATMOSPHERIC_PRESSURE_PA * c
        qa, qb, qc = volume * c, volume * a0 - liquid - gas * c, -gas * a0
        root = math.sqrt(qb * qb - 4 * qa * qc)
        p = (-qb + root) / (2 * qa) if qb <= 0 else 2 * qc / (-qb - root)
        return max(p, MIN_PRESSURE_PA)

    def port_pressure(self, level_m: float):
        """Pressure at a port: gas pressure plus any water above it."""
        level = self.get_level_m() if self._frozen_level is None else self._frozen_level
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
                 open_top: bool, initial_gas_mass: float = None, temperature_k: float = 293.15):
        # length and width don't apply to a cylinder, so volume is set below
        super().__init__(0, 0, height, initial_mass, open_top, initial_gas_mass, temperature_k)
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
                 open_top: bool, initial_gas_mass: float = None, temperature_k: float = 293.15):
        # the height of a sideways cylinder is its diameter
        super().__init__(diameter, diameter, initial_mass, open_top, initial_gas_mass, temperature_k)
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

class Atmosphere:
    """An endless source and sink of air. Give it a higher pressure to act as a
    compressed air supply. Water sent here leaves the simulation."""
    open_top = True

    def __init__(self, pressure_pa: float = ATMOSPHERIC_PRESSURE_PA, temperature_k: float = 293.15):
        self.pressure = pressure_pa
        self.temperature = temperature_k
        self.mass = 0.0       # total water drained here
        self.gas_mass = 0.0
        self.connections: dict = {}

    def port_pressure(self, level_m: float):
        return self.pressure

    def get_mass_above(self, level_m: float):
        return 0.0

    def get_port_level(self, node: Pipe):
        return self.connections.get(node, 0)

    def connect_outlet(self, pipe: Pipe, level_m: float = 0):
        self.connections[pipe] = level_m
        pipe.input_connection = self

    def connect_inlet(self, pipe: Pipe, level_m: float = 0):
        self.connections[pipe] = level_m
        pipe.output_connection = self

class Pipe:
    def __init__(self, diameter: float):
        self.diameter = diameter
        self.area_m2 = math.pi * ((diameter / 2) ** 2)
        self.input_connection: TankRect | Pipe = None
        self.output_connection: TankRect | Pipe = None
        self.flow_m3s = 0.0       # last water flow
        self.gas_flow_kgs = 0.0   # last gas flow
        self.phase = None         # "water", "gas" or None

    def connect_input(self, node: TankRect | Pipe):
        self.input_connection = node
        if isinstance(node, Pipe):
            node.output_connection = self

    def connect_output(self, node: TankRect | Pipe):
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

    def _ends(self):
        line = self._line()
        source, sink = self.get_ultimate_input(), self.get_ultimate_output()
        return line, source, sink, source.get_port_level(line[-1]), sink.get_port_level(line[0])

class _Line:
    """One run of pipes between two tanks, with everything that stays fixed
    during a tick worked out once."""

    def __init__(self, end_pipe: Pipe):
        self.pipes = end_pipe._line()
        self.source = source = end_pipe.get_ultimate_input()
        self.sink = sink = end_pipe.output_connection
        self.first, self.last = self.pipes[-1], self.pipes[0]
        z_in = source.get_port_level(self.first)
        z_out = sink.get_port_level(self.last)
        self.closed = any(p.flow_area() <= 0 for p in self.pipes)
        if self.closed:
            return

        curves = [p.head_curve() for p in self.pipes]
        self.shutoff = sum(c[0] for c in curves)
        droop = sum(c[1] for c in curves)
        area_sum = sum(p.flow_area() ** -2 for p in self.pipes)
        self.gas_area = area_sum ** -0.5

        self.wet_in = source.get_mass_above(z_in) > 0
        self.wet_out = sink.get_mass_above(z_out) > 0
        # water standing above each port
        self.head_in = source.port_pressure(z_in) - source.pressure
        self.head_out = sink.port_pressure(z_out) - sink.pressure

        rho = (source if isinstance(source, TankRect) else sink).get_density_m3()
        self.elevation = rho * GRAVITY * (z_in - z_out)
        # Orifice losses: dP = rho/2 * (Q/(Cd*A))^2, TODO: real discharge coefficients
        self.rho_in = source.get_density_m3() if isinstance(source, TankRect) else rho
        self.rho_out = sink.get_density_m3() if isinstance(sink, TankRect) else rho
        self.resist_in = self.rho_in / 2 * area_sum + droop
        self.resist_out = self.rho_out / 2 * area_sum + droop

    def rate(self):
        """(phase, kg/s) at the current tank pressures. Negative is reverse flow."""
        if self.closed:
            return None, 0.0
        p_in = self.source.pressure + self.head_in
        p_out = self.sink.pressure + self.head_out
        pumping = self.shutoff > 0  # turning pumps have check valves

        if self.wet_in or self.wet_out:
            drive = p_in - p_out + self.elevation + self.shutoff
            if self.wet_in and drive > 0:
                return "water", self.rho_in * math.sqrt(drive / self.resist_in)
            if self.wet_out and drive < 0 and not pumping:
                return "water", -self.rho_out * math.sqrt(-drive / self.resist_out)

        if not self.wet_in and p_in > p_out:
            return "gas", self._gas(p_in, p_out, self.source.temperature)
        if not self.wet_out and p_out > p_in and not pumping:
            return "gas", -self._gas(p_out, p_in, self.sink.temperature)
        return None, 0.0

    def _gas(self, p_up, p_down, temperature):
        """Compressible orifice flow, with the line lumped into one restriction."""
        k = AIR_HEAT_RATIO
        r = max(p_down / p_up, (2 / (k + 1)) ** (k / (k - 1)))  # choked below this
        flux = math.sqrt(max(2 * k / (k - 1) * p_up * p_up / (AIR_GAS_CONSTANT * temperature)
                             * (r ** (2 / k) - r ** ((k + 1) / k)), 0))
        return self.gas_area * flux

def _solve(f, guess, low, high, tolerance):
    """Root of an increasing function between low and high, starting near guess."""
    x, fx = guess, f(guess)
    if abs(fx) <= tolerance:
        return x
    step = 1.001
    while True:  # walk away from the guess until the sign changes
        other = min(x * step, high) if fx < 0 else max(x / step, low)
        f_other = f(other)
        if (f_other > 0) != (fx > 0) or other in (low, high):
            break
        x, fx, step = other, f_other, step * step * 2
    if (f_other > 0) == (fx > 0):
        return other  # no root in range
    a, fa, b, fb = x, fx, other, f_other
    side = 0
    for _ in range(80):  # Illinois method: false position that can't stall
        x = (a * fb - b * fa) / (fb - fa)
        fx = f(x)
        if abs(fx) <= tolerance or abs(b - a) <= 1e-12 * abs(x):
            break
        if (fx > 0) == (fb > 0):
            b, fb = x, fx
            if side == -1:
                fa /= 2
            side = -1
        else:
            a, fa = x, fx
            if side == 1:
                fb /= 2
            side = 1
    return x

def _simulate(pipes, delta: float):
    """Advance every line by delta seconds, solving them together. Takes the
    last pipe of each line. Closed tank pressures are solved at the end of the
    step, so small or full headers stay stable."""
    ends = []
    for pipe in dict.fromkeys(pipes):
        if (isinstance(pipe.output_connection, (TankRect, Atmosphere))
                and isinstance(pipe.get_ultimate_input(), (TankRect, Atmosphere))):
            ends.append(pipe)
            for p in pipe._line():
                p.phase, p.flow_m3s, p.gas_flow_kgs = None, 0.0, 0.0

    tanks = list(dict.fromkeys(t for p in ends
                               for t in (p.get_ultimate_input(), p.output_connection)))
    nodes = [t for t in tanks if not t.open_top]
    start = {t: t.pressure for t in nodes}
    try:
        for t in tanks:
            if isinstance(t, TankRect):
                t._frozen_level = t.get_level_m()
        for t in nodes:
            t._trial_pressure = start[t]
        lines = [_Line(p) for p in ends]
        live = [l for l in lines if not l.closed]
        touching = {t: [l for l in live if t in (l.source, l.sink)] for t in nodes}
        fixed = {t: (t.tank_volume / 1000, t.mass, t.gas_mass, t.get_density_m3(),
                     AIR_GAS_CONSTANT * t.temperature) for t in nodes}

        def excess(tank):
            """Volume the contents would need beyond the tank's size at the trial pressure."""
            volume, water, gas, rho, rt = fixed[tank]
            for line in touching[tank]:
                phase, rate = line.rate()
                if phase is not None:
                    change = rate * delta if tank is line.sink else -rate * delta
                    if phase == "water":
                        water += change
                    else:
                        gas += change
            p = tank._trial_pressure
            squeeze = 1 + max(p - ATMOSPHERIC_PRESSURE_PA, 0) / WATER_BULK_MODULUS
            return water / rho / squeeze + max(gas, 0) * rt / p - volume

        for _ in range(60):
            before = [t._trial_pressure for t in nodes]
            for t in nodes:
                # solved in u = 1/pressure, where the gas law is a straight line
                def error(u, t=t):
                    t._trial_pressure = 1 / u
                    return excess(t)
                u = _solve(error, 1 / t._trial_pressure, 1e-10, 1 / MIN_PRESSURE_PA,
                           1e-10 * fixed[t][0])
                t._trial_pressure = 1 / u
            if len(nodes) > 1:
                # Shift all pressures together; speeds up strongly linked headers
                base = [t._trial_pressure for t in nodes]

                def error(u):
                    for t, p in zip(nodes, base):
                        t._trial_pressure = max(p / u, MIN_PRESSURE_PA)
                    return sum(excess(t) for t in nodes)
                error(_solve(error, 1.0, 0.5, 2.0, 1e-10 * sum(fixed[t][0] for t in nodes)))
            if all(abs(t._trial_pressure - p) <= 1e-6 * p for t, p in zip(nodes, before)):
                break

        rates = {pipe: line.rate() for pipe, line in zip(ends, lines)}
        moves = {pipe: abs(rate) * delta for pipe, (_, rate) in rates.items()}
        lines = [(line.last, line.source, line.sink) for line in lines]

        # No tank can give out more than it has plus what is coming in
        for _ in range(3):
            for tank in tanks:
                if not isinstance(tank, TankRect):
                    continue
                for kind in ("water", "gas"):
                    if kind == "gas" and tank.open_top:
                        continue
                    out, incoming, stock = [], 0.0, 0.0
                    for pipe, source, sink in lines:
                        phase, rate = rates[pipe]
                        if phase != kind or tank not in (source, sink):
                            continue
                        if tank is (source if rate > 0 else sink):
                            out.append(pipe)
                            if kind == "water":
                                port = pipe._line()[-1] if tank is source else pipe
                                stock = max(stock, tank.get_mass_above(tank.get_port_level(port)))
                            else:
                                stock = tank.gas_mass
                        else:
                            incoming += moves[pipe]
                    total = sum(moves[p] for p in out)
                    # a full closed tank is limited by its pressure, not a water level
                    full = kind == "water" and not tank.open_top and tank._frozen_level >= 0.999 * tank.height
                    if total > stock + incoming and not full:
                        for p in out:
                            moves[p] *= (stock + incoming) / total

        for pipe, source, sink in lines:
            phase, rate = rates[pipe]
            if phase is None:
                continue
            signed = math.copysign(moves[pipe], rate)
            attr = "mass" if phase == "water" else "gas_mass"
            setattr(source, attr, max(getattr(source, attr) - signed, 0))
            setattr(sink, attr, getattr(sink, attr) + signed)
            density = (source if rate > 0 else sink).get_density_m3() if phase == "water" else 1
            for p in pipe._line():
                p.phase = phase
                if phase == "water":
                    p.flow_m3s = signed / density / delta
                else:
                    p.gas_flow_kgs = signed / delta
    finally:
        for t in tanks:
            if isinstance(t, TankRect):
                t._trial_pressure = t._frozen_level = None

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
        # driving into the end of travel locks the shaft, which stalls a motor
        at_end = self.percent_open >= 100 if self.direction > 0 else self.percent_open <= 0
        self.prime_mover.update(delta, self.load_percent, constant_torque=True, locked=at_end)
        if at_end:
            return
        turns = self.prime_mover.GetSpeed(self.load_percent) * delta / 60
        self.set_percent_open(self.percent_open
                              + self.direction * 100 * turns / self.rotations_required)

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

class Pump(Pipe):
    """Centrifugal pump. The curve passes through the rated point
    (normal_flow_ls, normal_pressure_pa) with shutoff pressure at 4/3 of rated,
    and scales with speed by the affinity laws."""

    def __init__(self, NormalFlowLs: float, NormalPressurePa: float,
                 prime_mover: PrimeMover, diameter: float = 0.1):
        super().__init__(diameter)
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
        shutoff = 4 / 3 * self.normal_pressure_pa * ratio ** 2
        droop = self.normal_pressure_pa / (3 * rated_flow ** 2)
        return shutoff, droop

    # TODO: cavitation / NPSH

class FluidRegistry:
    """The fluid items to simulate. Tanks are found through the pipes connected
    to them, and registering any pipe, valve or pump simulates its whole line."""

    def __init__(self):
        self._items: dict = {}  # a dict keeps registration order without duplicates

    def register(self, *items):
        for item in items:
            if not isinstance(item, (TankRect, Atmosphere, Pipe)):
                raise TypeError(f"Not a fluid item: {item!r}")
            self._items[item] = None

    def unregister(self, *items):
        for item in items:
            self._items.pop(item, None)

    def get_line_ends(self):
        """The last pipe of every line that has a registered pipe."""
        ends = {}
        for item in self._items:
            if isinstance(item, Pipe):
                while isinstance(item.output_connection, Pipe):
                    item = item.output_connection
                ends[item] = None
        return list(ends)

class Fluid(SimulationModule):
    def __init__(self):
        super().__init__()

        self._data = SimulationModuleData()

        self._data.REGISTRY = FluidRegistry()

    def OnModulesLoaded(self, world):
        super().OnModulesLoaded(world)

    def OnRegister(self,world:SimulationContext) -> None:

        world.SimulationStateRegistry.SetState("Fluid",self._data)

    def OnTick(self,world:SimulationContext,ctx:TickContext) -> None:
        delta = ctx.Delta  # seconds
        if delta > 0:
            ends = self._data.REGISTRY.get_line_ends()
            for end in ends:
                for pipe in end._line():
                    if isinstance(pipe, (Pump, Valve)):
                        pipe.update_drive(delta)
            _simulate(ends, delta)