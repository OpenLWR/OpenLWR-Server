from server.simulation.simulation import SimulationModule, SimulationContext, TickContext, SimulationModuleData
from server import devices
from simulation.device_types import AnnunciatorHorn, AnnunciatorBoard, AnnunciatorState, Pushbutton

class Annunciators(SimulationModule):
    def __init__(self):
        super().__init__()
        self.horns = []
        self._data = SimulationModuleData()

        self._data.P603_A7 = AnnunciatorBoard("P603_A7",
            ["125VDCLOSS","REACTORSCRAMA1ANDB1LOGIC",None,None,None,None,None,None,
            None,None,None,None,None,None,None,None,
            None,None,None,"HALFSCRAMSYSTEMA"]
                                        )
        self.P603_ACK = Pushbutton("P603_ACK")
        self.P603_RESET = Pushbutton("P603_RESET")

        devices.REGISTRY.add_device(self._data.P603_A7)
        devices.REGISTRY.add_device(self.P603_ACK)
        devices.REGISTRY.add_device(self.P603_RESET)

    def OnSimulationStart(self, world: SimulationContext):
        self.horns.append(AnnunciatorHorn("P603_HORN", [self._data.P603_A7]))
        self.horns.append(AnnunciatorHorn("P603_RINGBACK_HORN", [self._data.P603_A7], AnnunciatorState.Slow))

        for horn in self.horns:
            devices.REGISTRY.add_device(horn)

    def OnRegister(self, world):
        world.SimulationStateRegistry.SetState("Annunciators",self._data)

    def SilenceAllNotRingback(self):
        horn:AnnunciatorHorn
        for horn in self.horns:
            if "RINGBACK" not in horn._name:
                horn.silence()

    def OnTick(self, world: SimulationContext, ctx: TickContext):
        for horn in self.horns:
            horn.update()

        # Debounce follows the button, so each press only acts once however long it's held
        ack_pressed = self.P603_ACK.get_field_by_id(0).value
        if ack_pressed and not self.P603_ACK.Debounce:
            self._data.P603_A7.ack_all()
            self.SilenceAllNotRingback()
        self.P603_ACK.Debounce = ack_pressed

        reset_pressed = self.P603_RESET.get_field_by_id(0).value
        if reset_pressed and not self.P603_RESET.Debounce:
            self._data.P603_A7.reset_all()
        self.P603_RESET.Debounce = reset_pressed