import math
import random
from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from server import devices
import numpy as np
from simulation.device_types import Gauge, DeviceAPRMODA

# this reactor sim was written with AI until we have mak's nuclear sim
# yes it is modified by me (watchful) to behave correctly and accurately

RATED_THERMAL_POWER = 3486.0e6  # Watts (3486 MWt)

# Core-average neutron population per node that corresponds to 100% rated power.
# This is the only tuning knob for heat output: the rods-in source level (~23) works
# out to about 1e-9 of rated, which is roughly where the source range should sit.
RATED_NEUTRON_POPULATION = 2.5e10

RATED_CORE_FLOW = 13671.0  # kg/s (108.5 Mlb/hr)

# Fuel heating
FUEL_HEAT_CAPACITY = 4.7e7      # J/K for the whole core (about 156 t of UO2 at 300 J/(kg K))
RATED_FUEL_DELTA_T = 400.0      # K, average fuel temperature above the coolant at rated power

# Voiding
WATER_HEAT_CAPACITY = 4186.0    # J/(kg K), same as the fluid simulation
# The cross section terms in GetKeff were tuned for a value of 0 at the bottom of the core
# and 0.4 at the top, where the real void fraction is about 0.75. This scales one to the other.
# Raise it to make voids push back harder (less power for the same rods and flow).
VOID_FEEDBACK = 0.53
VOID_SLIP_RATIO = 1.5           # steam moves this much faster than the water around it

# Natural circulation: fraction of rated core flow with the pumps off, reached at 40% core
# voids and above.
NATURAL_CIRCULATION_FRACTION = 0.30
MINIMUM_FLOW_FRACTION = 0.03    # a heated core always turns over a little water
NATURAL_CIRCULATION_LAG = 3.0   # seconds

# Saturated steam properties (IAPWS-IF97)
SAT_PRESSURE    = [1.0e4, 5.0e4, 1.01325e5, 5.0e5, 1.0e6, 2.0e6, 4.0e6, 6.0e6, 7.0e6, 8.0e6, 1.0e7]     # Pa
SAT_LATENT_HEAT = [2.392e6, 2.305e6, 2.257e6, 2.108e6, 2.014e6, 1.890e6, 1.714e6, 1.571e6, 1.505e6, 1.442e6, 1.318e6]  # J/kg
SAT_STEAM_DENSITY = [0.068, 0.309, 0.598, 2.668, 5.145, 10.04, 20.09, 30.82, 36.52, 42.50, 55.45]      # kg/m^3

def _saturation_pressure(temp_k):
    """Same equation as saturation_pressure() in the fluid simulation."""
    tau = 1 - temp_k / 647.096
    series = (-7.85951783 * tau + 1.84408259 * tau ** 1.5 - 11.7866497 * tau ** 3
              + 22.6807411 * tau ** 3.5 - 15.9618719 * tau ** 4 + 1.80122502 * tau ** 7.5)
    return 22.064e6 * np.exp(647.096 / temp_k * series)

_SAT_T = np.arange(273.16, 645.0, 0.25)
_SAT_LOG_P = np.log(_saturation_pressure(_SAT_T))

def saturation_temperature(pressure_pa):
    """Boiling point in K at this absolute pressure."""
    return float(np.interp(math.log(pressure_pa), _SAT_LOG_P, _SAT_T))

# Scram accumulators
ACCUMULATOR_FULL_PSIG = 1100.0       # nitrogen pressure, fully charged
ACCUMULATOR_PRECHARGE_PSIG = 575.0   # nitrogen pressure with no water in it
ACCUMULATOR_GAS_IN3 = 2050.0         # nitrogen volume when fully charged

class FuelNode:
    """Represents a single axial slice/node within a fuel assembly."""
    def __init__(self, node_index, total_nodes):
        self.node_index = node_index
        self.total_nodes = total_nodes

        # Both are worked out every tick from the heat picked up on the way up the channel
        self.steam_quality = 0.0  # fraction of the flow (by mass) that is steam
        self.void_fraction = 0.0  # fraction of the channel (by volume) that is steam

        self.insertion = 1.0  # Fraction of this node covered by control rod (0.0 to 1.0)
        self.temperature = 293.0  # Fuel temperature, Kelvin
        self.neutron_population = 24.0
        self.startup_source = 5.2

        self.reactivity_bias = random.uniform(-0.0055, 0.0055)

    def GetKeff(self, effective_insertion=None):
        ins = self.insertion if effective_insertion is None else effective_insertion

        voids = self.void_fraction * VOID_FEEDBACK

        # a majority of these values are from R304B
        # some may be modified to make the physics behave correctly
        
        # Physics factors
        fast_fission = 1.04 + (0.00875 * voids)
        fast_nonleakage = 0.865
        resonance_escape = (0.957 - (0.10 * voids)) - (0.00392 * math.sqrt(self.temperature))
        
        lt_unrod = 0.95 - (0.04 * voids)
        lt_rod = 0.861 - (0.02 * voids)
        thermal_nonleakage = ((1.0 - ins) * lt_unrod) + (ins * lt_rod)
        
        f_unrod = 0.85 - (0.1375 * voids)
        f_rod = 0.60 - (0.03 * voids)
        thermal_utilization = ((1.0 - ins) * f_unrod) + (ins * f_rod)
        
        reproduction = 2.02

        base_keff = (fast_fission * fast_nonleakage * resonance_escape * 
                     thermal_nonleakage * thermal_utilization * reproduction)
        return base_keff + self.reactivity_bias

    def GetHeatOutput(self, rated_node_power):
        """Fission heat from this node in Watts. Proportional to neutron population."""
        return rated_node_power * (self.neutron_population / RATED_NEUTRON_POPULATION)


class FuelAssembly:
    """Represents a full vertical fuel assembly consisting of multiple axial slices."""
    def __init__(self, rod_name, num_slices=24):
        self.rod_name = rod_name
        self.num_slices = num_slices
        self.notch = 0
        
        # Internal stack of axial nodes
        self.nodes = [FuelNode(z, num_slices) for z in range(num_slices)]

        # Control rod drive
        self.accumulator_press = ACCUMULATOR_FULL_PSIG
        self.scrammed = False   # True opens this rod's scram valves
        self.scram_time = 0.0   # seconds since they opened
        self.sdv = 0 if int(rod_name[:2]) <= 30 else 1  # TODO: real assignments

    def MoveAccumulatorWater(self, water_in3):
        """Charge the accumulator with water, or discharge it if negative."""
        full = ACCUMULATOR_FULL_PSIG + 14.7
        press = self.accumulator_press
        if water_in3 > 0:
            press = max(press, ACCUMULATOR_PRECHARGE_PSIG)
        gas = ACCUMULATOR_GAS_IN3 * (full / (press + 14.7)) ** (1 / 1.4)
        gas = max(gas - water_in3, ACCUMULATOR_GAS_IN3)
        self.accumulator_press = full * (ACCUMULATOR_GAS_IN3 / gas) ** 1.4 - 14.7

    def SetPosition(self, notch):
        self.notch = max(0, min(48, notch))
        # Continuous rod tip position in terms of node index (0 to num_slices)
        rod_tip_position = (self.notch / 48.0) * self.num_slices

        # BWR control rods insert from the BOTTOM (node 0 up towards num_slices)
        for z, node in enumerate(self.nodes):
            if rod_tip_position <= z:
                # Rod hasn't reached this node yet -> Fully inserted/shielded by rod below
                node.insertion = 1.0
            elif rod_tip_position >= z + 1:
                # Rod withdrawn past this node entirely
                node.insertion = 0.0
            else:
                # Partial insertion for intermediate notch positions
                node.insertion = 1.0 - (rod_tip_position - z)

    def __getitem__(self, idx):
        """Allows direct indexing like assembly[z] to access axial nodes."""
        return self.nodes[idx]

    def __len__(self):
        return len(self.nodes)


class SRMDetector:
    def __init__(self, core_channel_assembly, target_slice):
        self.assembly = core_channel_assembly
        self.target_slice = target_slice
        self.LastNeutronCount = 100.0  

    def GetFlux(self):
        return self.assembly[self.target_slice].neutron_population
    
    def GetPeriod(self, delta_t):
        flux = self.GetFlux()
        if flux <= 0 or self.LastNeutronCount <= 0 or flux == self.LastNeutronCount:
            self.LastNeutronCount = flux
            return float('inf')
            
        period = delta_t / math.log(flux / self.LastNeutronCount)
        self.LastNeutronCount = flux
        return period

class ReactorSimulationData(SimulationModuleData):
    reactor_matrix = []
    num_slices = 24
    SRMA: SRMDetector
    thermal_power = 0.0   # Fission power, Watts. Heats the fuel.
    coolant_heat = 0.0    # Heat passing from the fuel to the water, Watts. Goes to the RPV.
    heat_energy = 0.0     # coolant_heat over the last tick, Joules
    axial_power = [0.0] * num_slices  # Fission power per axial slice, Watts (index 0 = bottom of core)

    core_flow = 0.0            # kg/s, total through the core
    natural_circulation = 0.0  # kg/s, what the core would get with no pumps
    average_void = 0.0         # core average void fraction, 0 to 1
    average_fuel_temperature = 293.0  # K
    max_fuel_temperature = 293.0      # K

    def __init__(self):
        super().__init__()
        self.recirculation = {}  # pipe -> jet pump ratio

    def ConnectRecirculation(self, pipe, jet_pump_ratio=0.0):
        """Let a pipe or pump in the fluid simulation push water through the core.

        Core flow from this loop = the pipe's flow * (1 + jet_pump_ratio), where
        jet_pump_ratio is the kg of extra water jet pumps drag along per kg pumped.
        Leave it at 0 if the pipe carries the full core flow. Call once per loop."""
        self.recirculation[pipe] = jet_pump_ratio

    def DisconnectRecirculation(self, pipe):
        self.recirculation.pop(pipe, None)

    def GetForcedFlow(self, water_density):
        """kg/s pushed through the core by all connected loops."""
        flow = sum(pipe.flow_m3s * (1 + ratio) for pipe, ratio in self.recirculation.items())
        return max(flow * water_density, 0.0)


class Reactor(SimulationModule):
    State = ReactorSimulationData()
    _data = SimulationModuleData()
    def __init__(self):
        super().__init__()

        self._data.State = self.State
        # The registry holds _data until the first tick and State afterwards. This makes
        # GetState("reactor").State work at any time.
        self.State.State = self.State

        template = [
            [0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0],
            [0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0],
            [0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0],
            [0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0],#47
            [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],#43
            [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],#39
            [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],#35
            [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],#31
            [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],#27
            [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],#23
            [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],#19
            [0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0],#15
            [0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0],#11
            [0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0],#07
            [0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0] #03
        ]
        
        for r in range(len(template)):
            row_list = []
            for c in range(len(template[0])):
                if template[r][c] == 1:
                    rodx = (c*4)+2
                    if rodx <= 9:
                        rodx = f"0{rodx}"
                    rody = (abs(r-(len(template[0])-1))*4)+3
                    if rody <= 9:
                        rody = f"0{rody}"

                    print(rodx,rody)
                    assembly = FuelAssembly(rod_name=f"{rodx}-{rody}", num_slices=self.State.num_slices)
                    row_list.append(assembly)
                else:
                    row_list.append(0)
            self.State.reactor_matrix.append(row_list)

        # Rated power split evenly over every fuel node in the core
        node_count = sum(len(a) for row in self.State.reactor_matrix for a in row if a != 0)
        self.rated_node_power = RATED_THERMAL_POWER / node_count
        self.node_count = node_count
        self.assembly_count = node_count // self.State.num_slices
        self.node_heat_capacity = FUEL_HEAT_CAPACITY / node_count            # J/K
        self.node_conductance = self.rated_node_power / RATED_FUEL_DELTA_T   # W/K
        self._fuel_started = False

        self.SRM_A_LEVEL = Gauge("SRM_A_LEVEL")

        devices.REGISTRY.add_device(self.SRM_A_LEVEL)

        self.APRM_ODA_LEFT = DeviceAPRMODA("APRM_ODA_LEFT")

        devices.REGISTRY.add_device(self.APRM_ODA_LEFT)
            
        self.State.SRMA = SRMDetector(self.State.reactor_matrix[3][3], target_slice=6)

    def OnRegister(self,world:SimulationContext) -> None:

        world.SimulationStateRegistry.SetState("reactor",self._data)

    def UpdateCoreFlow(self, water_density, delta_t):
        state = self.State
        fraction = max(NATURAL_CIRCULATION_FRACTION * math.sqrt(min(state.average_void / 0.4, 1.0)),
                       MINIMUM_FLOW_FRACTION)
        state.natural_circulation += ((fraction * RATED_CORE_FLOW - state.natural_circulation)
                                      * (1 - math.exp(-delta_t / NATURAL_CIRCULATION_LAG)))
        state.core_flow = max(state.GetForcedFlow(water_density), state.natural_circulation,
                              MINIMUM_FLOW_FRACTION * RATED_CORE_FLOW)

    def UpdateThermal(self, rpv, delta_t):
        """Heat the fuel, pass its heat to the water, and boil that water on the way up."""
        state = self.State
        inlet_temperature = rpv.temperature
        pressure = rpv.pressure
        water_density = rpv.get_density_m3()

        self.UpdateCoreFlow(water_density, delta_t)
        channel_flow = state.core_flow / self.assembly_count

        boiling_point = saturation_temperature(pressure)
        latent_heat = float(np.interp(pressure, SAT_PRESSURE, SAT_LATENT_HEAT))
        steam_density = float(np.interp(pressure, SAT_PRESSURE, SAT_STEAM_DENSITY))
        slip = VOID_SLIP_RATIO * steam_density / water_density
        # J/kg the water still needs before it starts to boil
        subcooling = max(boiling_point - inlet_temperature, 0.0) * WATER_HEAT_CAPACITY

        conductance = self.node_conductance
        # exact solution over the tick, so a long tick can't overshoot
        decay = math.exp(-delta_t * conductance / self.node_heat_capacity)
        stored_per_k = self.node_heat_capacity / delta_t

        coolant_heat = total_void = total_temperature = hottest = 0.0
        for row in state.reactor_matrix:
            for assembly in row:
                if assembly == 0:
                    continue
                gained = -subcooling  # J/kg relative to boiling
                for node in assembly.nodes:
                    if not self._fuel_started:  # begin in balance with the vessel
                        node.temperature = inlet_temperature
                    power = node.GetHeatOutput(self.rated_node_power)
                    coolant_temperature = min(boiling_point + gained / WATER_HEAT_CAPACITY, boiling_point)
                    settled = coolant_temperature + power / conductance
                    temperature = settled + (node.temperature - settled) * decay
                    heat = power - (temperature - node.temperature) * stored_per_k
                    node.temperature = temperature

                    middle = gained + 0.5 * heat / channel_flow
                    gained += heat / channel_flow
                    quality = min(max(middle / latent_heat, 0.0), 1.0)
                    node.steam_quality = quality
                    node.void_fraction = quality / (quality + (1 - quality) * slip)

                    coolant_heat += heat
                    total_void += node.void_fraction
                    total_temperature += temperature
                    if temperature > hottest:
                        hottest = temperature
        self._fuel_started = True

        state.coolant_heat = coolant_heat
        state.heat_energy = coolant_heat * delta_t
        state.average_void = total_void / self.node_count
        state.average_fuel_temperature = total_temperature / self.node_count
        state.max_fuel_temperature = hottest

        rpv.set_heat_input(coolant_heat)  # Watts, not Joules

    def OnTick(self, world: SimulationContext, ctx: TickContext):
        delta_t = ctx.Delta
        if delta_t <= 0:
            return

        self.UpdateThermal(world.SimulationStateRegistry.GetState("CRD").RPV, delta_t)

        rows = len(self.State.reactor_matrix)
        cols = len(self.State.reactor_matrix[0])
        delta_n_matrix = [[[0.0 for _ in range(self.State.num_slices)] for _ in range(cols)] for _ in range(rows)]
        
        radial_diffusion_rate = 0.8 * delta_t 
        axial_diffusion_rate = 0.4 * delta_t 

        for r in range(rows):
            for c in range(cols):
                assembly = self.State.reactor_matrix[r][c]
                if assembly == 0:
                    continue
                
                for z in range(self.State.num_slices):
                    node = assembly[z]
                    n_current = node.neutron_population
                    
                    neighbors_coords = [(r-1, c), (r+1, c), (r, c-1), (r, c+1)]
                    total_insertion = node.insertion
                    valid_count = 1
                    
                    for nr, nc in neighbors_coords:
                        if 0 <= nr < rows and 0 <= nc < cols:
                            neighbor_assembly = self.State.reactor_matrix[nr][nc]
                            if neighbor_assembly != 0:
                                total_insertion += neighbor_assembly[z].insertion
                                valid_count += 1
                                
                    effective_insertion = total_insertion / valid_count
                    local_keff = node.GetKeff(effective_insertion)
                    
                    local_change = n_current * (local_keff - 1.0) * delta_t
                    source_injection = node.startup_source * delta_t
                    
                    net_diffusion = 0.0
                    for nr, nc in neighbors_coords:
                        if 0 <= nr < rows and 0 <= nc < cols:
                            neighbor_assembly = self.State.reactor_matrix[nr][nc]
                            if neighbor_assembly != 0:
                                net_diffusion += (neighbor_assembly[z].neutron_population - n_current) * radial_diffusion_rate
                            else:
                                net_diffusion -= n_current * (radial_diffusion_rate * 0.15)
                        else:
                            net_diffusion -= n_current * (radial_diffusion_rate * 0.15)
                            
                    if z > 0:
                        net_diffusion += (assembly[z-1].neutron_population - n_current) * axial_diffusion_rate
                    else:
                        net_diffusion -= n_current * (axial_diffusion_rate * 0.2)
                        
                    if z < self.State.num_slices - 1:
                        net_diffusion += (assembly[z+1].neutron_population - n_current) * axial_diffusion_rate
                    else:
                        net_diffusion -= n_current * (axial_diffusion_rate * 0.2)
                        
                    delta_n_matrix[r][c][z] = local_change + source_injection + net_diffusion

        # Update neutron populations and total up the heat they produce
        axial_power = [0.0] * self.State.num_slices
        for r in range(rows):
            for c in range(cols):
                assembly = self.State.reactor_matrix[r][c]
                if assembly != 0:
                    for z in range(self.State.num_slices):
                        assembly[z].neutron_population = max(0.0, assembly[z].neutron_population + delta_n_matrix[r][c][z])
                        axial_power[z] += assembly[z].GetHeatOutput(self.rated_node_power)

        self.State.axial_power = axial_power
        self.State.thermal_power = sum(axial_power)

        temp_power = self.State.thermal_power/RATED_THERMAL_POWER * 100

        self.SRM_A_LEVEL.set_field_value(0,np.double(math.log10(self.State.SRMA.GetFlux())))

        self.APRM_ODA_LEFT.update_channel(0,temp_power,stp=0,flow=0)

        world.SimulationStateRegistry.SetState("reactor",self.State) #unsure if required