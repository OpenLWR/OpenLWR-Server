from server import devices
import json
import numpy as np
from enum import Enum

class Gauge(devices.DeviceBase):
    def __init__(self, name: str):
        super().__init__(device_type="Gauge",name=name)
        self._fields = [devices.DeviceField("Value",0,np.double(0))]

class AnnunciatorState(Enum):
    Off = 0
    Fast = 1
    Solid = 2
    Slow = 3

class Annunciator:
    signal:bool = False
    active:bool = False
    acknowledged:bool = False
    index:int = 0
    def __init__(self, idx:int):
        self.index = idx
        
class AnnunciatorBoard(devices.DeviceBase):
    def __init__(self, name: str, annunciators: list[str | None]):
        super().__init__(device_type="AnnunciatorBoard", name=name)
        # Empty slots still get a placeholder field so list positions match field IDs
        self._fields = [
            devices.DeviceField(key if key is not None else f"Unused {idx}", idx, 0)
            for idx, key in enumerate(annunciators)
        ]
        self._annunciators = {
            key: Annunciator(idx)
            for idx, key in enumerate(annunciators)
            if key is not None
        }

    def set_signal_annunciator_by_string(self, name: str, active: bool):
        annun = self._annunciators[name]
        if not annun.signal and active and annun.acknowledged:  # re-alarm if process condition returns back abnormal during ringback
            annun.acknowledged = False
        annun.signal = active
        self._update_annunciator(annun)

    def ack_all(self):
        for annun in self._annunciators.values():
            if annun.active:
                annun.acknowledged = True
            self._update_annunciator(annun)

    def reset_all(self):
        for annun in self._annunciators.values():
            if annun.active and annun.acknowledged and not annun.signal:
                annun.active = False
                annun.acknowledged = False
            self._update_annunciator(annun)

    def _update_annunciator(self, annun: Annunciator):
        state: AnnunciatorState

        if annun.signal:
            annun.active = True

        if annun.active:
            if annun.acknowledged:
                if annun.signal:
                    state = AnnunciatorState.Solid
                else:
                    state = AnnunciatorState.Slow
            else:
                state = AnnunciatorState.Fast
        else:
            state = AnnunciatorState.Off

        self.set_field_value(annun.index, state.value)

class AnnunciatorHorn(devices.DeviceBase):
    """Sounds while any window on its boards is in trigger_state.
    Fast = alarm horn, Slow = ringback horn (acknowledged, condition cleared)."""
    def __init__(self, name: str, boards: list[AnnunciatorBoard], trigger_state: AnnunciatorState = AnnunciatorState.Fast):
        super().__init__(device_type="AnnunciatorHorn", name=name)
        self._fields = [
            devices.DeviceField("Sounding", 0, False),
            devices.DeviceField("Count", 1, 0),  # goes up on each new trigger, for single shot horns
        ]
        self._boards = boards
        self._trigger_state = trigger_state
        self._triggered = set()
        self._silenced = False

    def on_interaction(self, interaction_id, interaction_type, data):
        return (False, "No interactions permitted on this device")

    def silence(self):
        self._silenced = True

    def update(self):

        triggered = {
            (board.device_name, field.field_id)
            for board in self._boards
            for field in board.get_fields
            if field.value == self._trigger_state.value
        }
        if triggered - self._triggered:
            self._silenced = False
            self.set_field_value(1, self.get_field_by_id(1).value + 1)
        self._triggered = triggered

        self.set_field_value(0, bool(triggered) and not self._silenced)

class SBMBreaker(devices.DeviceBase):
    def __init__(self, name: str, start_position: int, flag: int):
        super().__init__(device_type="SBMBreaker", name=name)
        self._fields = [
            devices.DeviceField("Position", 0, start_position),
            devices.DeviceField("Flag", 1, flag), #0 - black 1 - green 2 - red
        ]

    def on_interaction(self, interaction_id, interaction_type, data):
        value = getattr(data, data.WhichOneof("data"))

        if data.field != 0:
            return (False, "Modifying this value is not permitted")

        if data.field == 0 and (value > 3 or value < 0):
            return (False, "Invalid switch position")

        self.set_field_value(data.field, value)

        if self.get_field_by_id(0).value == 0:  # switch flag
            self.set_field_value(1, 0)
        elif self.get_field_by_id(0).value == 1:
            self.set_field_value(1, 1)
        elif self.get_field_by_id(0).value == 3:
            self.set_field_value(1, 2)

        return (True, "")

class SBMSelector(devices.DeviceBase):
    def __init__(self, name: str,start_position: int):
        super().__init__(device_type="SBMSelector",name=name)
        self._fields = [devices.DeviceField("Position",0,start_position)]

    def on_interaction(self, interaction_id, interaction_type, data):
        value = getattr(data,data.WhichOneof("data"))
        self.set_field_value(data.field,value)

        return (True, "")

class Indicator(devices.DeviceBase):
    def __init__(self, name: str):
        super().__init__(device_type="Indicator", name=name)
        self._fields = [devices.DeviceField("Lit", 0, False)]

class Pushbutton(devices.DeviceBase):
    def __init__(self, name: str,start_position: bool = False):
        super().__init__(device_type="Pushbutton",name=name)
        self._fields = [devices.DeviceField("Pushed",0,start_position)]
        self.Debounce = False # helpful for adding debounce easily

    def on_interaction(self, interaction_id, interaction_type, data):
        value = getattr(data,data.WhichOneof("data"))
        self.set_field_value(data.field,value)
        print(value)

        return (True, "")


class DeviceRodSelect(devices.DeviceBase):
    def __init__(self, name: str,):
        super().__init__(device_type="RodSelect",name=name)
        self._fields = [devices.DeviceField("Rod",0,""),devices.DeviceField("Power",0,True)]
    
    def on_interaction(self, interaction_id, interaction_type, data):
        value = getattr(data,data.WhichOneof("data"))
        self.set_field_value(data.field,value)

        #TODO: some kind of checking to make sure the client didnt send a invalid rod select
    
        return (True, "")

class DeviceFCD(devices.DeviceBase):
    def __init__(self, name:str):
        super().__init__(device_type="FullCoreDisplay",name=name)
        self._fields = [
            devices.DeviceField("Power",0,True),
            devices.DeviceField("Fault",1,True),
            devices.DeviceField("Scram",2,""),
            devices.DeviceField("Accumulator",3,""),
            devices.DeviceField("AccumulatorAck",4,""),
            devices.DeviceField("FullIn",5,""),
            devices.DeviceField("FullOut",6,""),
            devices.DeviceField("Drift",7,""),
            devices.DeviceField("Select",8,""),
        ]

    def on_interaction(self, interaction_id, interaction_type, data):
       return (False, "No interactions permitted on this device")


class DeviceAPRMODA(devices.DeviceBase):

    CHANNEL_FIELDS = [
        ("OK", True),             # False = FAULT
        ("Bypass", False),
        ("OPRM", False),
        ("Trip", 0),              # 0 = off, 1 = active, 2 = cleared, memory still set
        ("LPRM", 0),              # same as Trip
        ("Alarm", 0),             # same as Trip
        ("SLO", False),
        ("RunMode", True),        # False = SET DOWN
        ("InstrumentMode", 0),    # 0 = OPERATE, 1 = OPER-SET, 2 = INOP-CAL, 3 = INOP-SET
        ("Banner", 0),            # 0 = none, 1 = trip enabled, 2 = anticipated, 3 = detected
        ("Flux", 0.0),
        ("STP", 0.0),
        ("Flow", 0.0),
        ("FluxLowSet", 5.0),
        ("FluxTripSet", 118.0),
        ("STPBlockSet", 108.0),
        ("STPTripSet", 112.9),
        ("FluxLowBox", 0),        # 0 = off, 1 = solid, 2 = hollow
        ("FluxTripBox", 0),
        ("STPBlockBox", 0),
        ("STPTripBox", 0),
    ]

    CHANNEL_COUNT = 2
    CHANNEL_SIZE = len(CHANNEL_FIELDS)
    OFFSETS = {name: i for i, (name, _) in enumerate(CHANNEL_FIELDS)}
    MEMORY_FIELDS = ("Trip", "LPRM", "Alarm", "FluxLowBox", "FluxTripBox", "STPBlockBox", "STPTripBox")

    DISPLAY_ON = CHANNEL_COUNT * CHANNEL_SIZE   # 42
    BUTTON_HELP = DISPLAY_ON + 1                # 43
    BUTTON_STABILITY = DISPLAY_ON + 2           # 44
    BUTTON_DISPLAY_OFF = DISPLAY_ON + 3         # 45
    BUTTON_ETC = DISPLAY_ON + 4                 # 46

    def __init__(self, name: str,):
        super().__init__(device_type="APRMODA",name=name)

        fields = [
            (f"CH{channel + 1}{name}", default)
            for channel in range(self.CHANNEL_COUNT)
            for name, default in self.CHANNEL_FIELDS
        ] + [("DisplayOn", True)] + [(f"Button{n}Push", False) for n in range(1, 5)]

        for index, (name, default) in enumerate(fields):
            self._fields.append(devices.DeviceField(name,index,default))

    def on_interaction(self, interaction_id, interaction_type, data):
        kind = data.WhichOneof("data")
        if kind is None:
            return (False, "No value given")
        value = getattr(data, kind)

        if not self.BUTTON_HELP <= data.field <= self.BUTTON_ETC:
            return (False, "Modifying this value is not permitted")

        if value not in (0, 1):
            return (False, "Invalid button state")

        pressed = bool(value)
        was_pressed = bool(self.get_field_by_id(data.field).value)
        self.set_field_value(data.field, pressed)

        if pressed and not was_pressed:
            self._on_button_pressed(data.field)

        return (True, "")

    def field_id(self, channel, name):
        return channel * self.CHANNEL_SIZE + self.OFFSETS[name]


    def latch(self, state, active):
        """1 while active, then 2 once it clears, until reset_memory()."""
        if active:
            return 1
        return 2 if state else 0


    def _on_button_pressed(self, button):
        if not self.get_field_by_id(self.DISPLAY_ON).value:
            self.set_field_value(self.DISPLAY_ON, True)   # any button wakes the display
        elif button == self.BUTTON_DISPLAY_OFF:
            self.set_field_value(self.DISPLAY_ON, False)
        # HELP, STABILITY and ETC have no screens yet

    def _get(self, channel, name):
        return self.get_field_by_id(self.field_id(channel, name)).value

    def _set(self, channel, name, value):
        # Only touch fields that changed, so unchanged ones aren't sent again
        if self._get(channel, name) != value:
            self.set_field_value(self.field_id(channel, name), value)

    def update_channel(self, channel, flux, stp, flow, run_mode=True, bypassed=False,
                       single_loop=False, lprm_alarm=False, fault=False, inop=False,
                       oprm_alarm=False, oprm_trip=False, instrument_mode=0):
        # Setpoints
        if run_mode:
            block_set = min(0.62 * flow + (56.0 if single_loop else 57.1), 108.0)
            flux_trip_set = 118.0
        else:
            block_set = 12.0
            flux_trip_set = 15.0
        stp_trip_set = min(0.62 * flow + (56.1 if single_loop else 60.9), 112.9)

        # Conditions
        downscale = run_mode and flux <= 5.0
        flux_trip = flux >= flux_trip_set
        stp_block = stp >= block_set
        stp_trip = stp >= stp_trip_set
        flow_upscale = flow >= 105.0 and not bypassed
        oprm_enabled = run_mode and flow <= 60.0 and stp >= 24.6
        oprm_alarm = oprm_alarm and oprm_enabled
        oprm_trip = oprm_trip and oprm_enabled

        # Readings and setpoint arrows
        self._set(channel, "Flux", round(flux, 1))
        self._set(channel, "STP", round(stp, 1))
        self._set(channel, "Flow", round(flow, 1))
        self._set(channel, "FluxTripSet", flux_trip_set)
        self._set(channel, "STPBlockSet", round(block_set, 1))
        self._set(channel, "STPTripSet", round(stp_trip_set, 1))

        # Header
        self._set(channel, "OK", not fault)
        self._set(channel, "Bypass", bypassed)
        self._set(channel, "OPRM", oprm_enabled)
        self._set(channel, "SLO", single_loop)
        self._set(channel, "RunMode", run_mode)
        self._set(channel, "InstrumentMode", instrument_mode)
        self._set(channel, "Banner", 3 if oprm_trip else 2 if oprm_alarm else 1 if oprm_enabled else 0)

        # Flags and boxes that remember a cleared condition
        active = {
            "Trip": flux_trip or stp_trip or oprm_trip or inop,
            "LPRM": lprm_alarm,
            "Alarm": stp_block or downscale or flow_upscale or oprm_alarm,
            "FluxLowBox": downscale,
            "FluxTripBox": flux_trip,
            "STPBlockBox": stp_block,
            "STPTripBox": stp_trip,
        }
        for name, is_active in active.items():
            self._set(channel, name, self.latch(self._get(channel, name), is_active))

    def reset_memory(self, channel):
        #Ack
        for name in self.MEMORY_FIELDS:
            if self._get(channel, name) == 2:
                self._set(channel, name, 0)

class DeviceDEHHMI(devices.DeviceBase):
    VALVES = ("BV1", "BV2", "BV3", "BV4", "TV1", "TV2", "TV3", "TV4", "GV1", "GV2", "GV3", "GV4")
    BUTTONS = ("Menu", "Trend", "Bypass", "Alarms", "Prev", "Main", "Turbine", "Valves")

    def __init__(self, name: str):
        super().__init__(device_type="DEHHMI", name=name)

        fields = [
            ("Demand", 0.0),        # %
            ("Pressure", 0.0),      # PSIG
            ("Megawatts", 0.0),     # MW
            ("RPM", 0.0),
        ]
        fields += [(f"{valve}Position", 0.0) for valve in self.VALVES]  # %
        fields += [
            ("TurbineStatus", ""),
            ("Alarms", "[]"),       # JSON list of every active alarm, see update()
            ("Time", ""),
            ("Date", ""),
        ]
        fields += [(f"Button{button}", False) for button in self.BUTTONS]

        self._fields = [devices.DeviceField(key, index, default) for index, (key, default) in enumerate(fields)]
        self._ids = {key: index for index, (key, _) in enumerate(fields)}
        self._button_ids = {self._ids[f"Button{button}"] for button in self.BUTTONS}

    def get(self, name: str):
        return self._fields[self._ids[name]].value

    def set(self, name: str, value):
        return self.set_field_value(self._ids[name], value)

    def update(self, demand, pressure, megawatts, rpm, bv, tv, gv, turbine_status, alarms, time, date):
        # bv, tv, gv: list of 4 positions each
        # alarms: list of dicts with tag, comment, level, date and time
        self.set("Demand", float(demand))
        self.set("Pressure", float(pressure))
        self.set("Megawatts", float(megawatts))
        self.set("RPM", float(rpm))

        for valve, position in zip(self.VALVES, [*bv, *tv, *gv], strict=True):
            self.set(f"{valve}Position", float(position))

        self.set("TurbineStatus", turbine_status)
        self.set("Alarms", json.dumps(alarms, separators=(",", ":")))
        self.set("Time", time)
        self.set("Date", date)

    def on_interaction(self, interaction_id, interaction_type, data):
        if data.field not in self._button_ids:
            return (False, "Modifying this value is not permitted")

        if data.WhichOneof("data") != "bool_value":
            return (False, "Invalid button state")

        self.set_field_value(data.field, data.bool_value)

        return (True, "")
