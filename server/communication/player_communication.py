import server.protocols.rec_pb2 as rec_proto
import server.protocols.player_pb2 as player_proto
from server.communication.rec_communication import RecCommunication,RecStatus
import server.communication.uec_communication as uec_communication

rec_communication = RecCommunication()

def CreateRECPlayerUpdate(player_id, name, offline, nonvisible):
    msg = player_proto.RECPlayerUpdate()
    msg.player_id = player_id
    msg.player_name = name
    msg.offline = offline
    msg.nonvisible = nonvisible
    return rec_communication.CreateRecEvent(0x00000100, 0, msg.SerializeToString())

def UECPlayerUpdateFromMove(uec_session_id, player_id, player_move):
    msg = player_proto.UECPlayerUpdate()
    msg.player_id = player_id
    msg.x = player_move.x
    msg.y = player_move.y
    msg.z = player_move.z
    msg.yaw = player_move.yaw

    return uec_communication.CreateUECMessage(uec_session_id, 0x00000100, msg.SerializeToString())
    
