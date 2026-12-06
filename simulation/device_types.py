from server import devices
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
    def __init__(self, name: str, annunciators: list[str]):
        super().__init__(device_type="AnnunciatorBoard",name=name)
        self._fields = [devices.DeviceField(annunciators[idx], idx, 0) for idx in range(len(annunciators))]
        self._annunciators = {key: Annunciator(idx) for idx, key in enumerate(annunciators)}

    def set_signal_annunciator_by_string(self, name: str, active: bool):

        annun = self._annunciators[name]
        if annun.signal == False and active and annun.acknowledged: #re-alarm if process condition returns back abnormal during ringback
            annun.acknowledged = False
        annun.signal = active
        self._update_annunciator(annun)

    def ack_all(self):
        annun:Annunciator
        for annun in self._annunciators.items():
            if annun.active:
                annun.acknowledged = True
            self._update_annunciator(annun)

    def reset_all(self):
        annun:Annunciator
        for annun in self._annunciators.items():
            if annun.active and annun.acknowledged and annun.signal == False:
                annun.active = False
                annun.acknowledged = False
            self._update_annunciator(annun)

    def _update_annunciator(self,annun:Annunciator):
        state:AnnunciatorState

        if annun.signal == True:
            annun.active = True

        if annun.active:
            if annun.acknowledged:
                if annun.signal:
                    state = AnnunciatorState.Slow
                else:
                    state = AnnunciatorState.Solid
            else:
                state = AnnunciatorState.Fast
        else:
            state = AnnunciatorState.Off

        self.set_field_value(annun.index,state.value)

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