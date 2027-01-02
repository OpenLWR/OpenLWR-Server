import server.protocols.uec_pb2 as uec_proto
from google.protobuf.any import Any

def CreateUECMessage(session_id, event_type, payload):
    msg = uec_proto.UECMessage()
    msg.header.magic_number = 0x1312
    msg.header.protocol_version = 1
    msg.seq = 0 # TODO
    msg.tick_hint = 0 # TODO

    msg.session_id = session_id
    msg.event_type = event_type
    msg.payload = payload

    anymsg = Any()
    anymsg.Pack(msg)
    
    return anymsg
