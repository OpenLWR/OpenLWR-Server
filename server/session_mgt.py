import numpy as np
from enum import Enum
import socket
from google.protobuf import message
import google.protobuf.any as any
import server.protocols.common_pb2 as common_proto
import server.protocols.rec_pb2 as rec_proto
import server.protocols.ubc_pb2 as ubc_proto
import server.protocols.uec_pb2 as uec_proto
import server.protocols.player_pb2 as ext_player_proto
from server.communication.rec_communication import RecCommunication,RecStatus
from server.communication.ubc_communication import UbcCommunication
import server.communication.player_communication as player_communication
import config
import time
from events import Events
import threading
import server.devices as devices
import struct
rec_communication = RecCommunication()
ubc_communication = UbcCommunication()

class SessionManager:
    def __init__(self,ip:str,port:int):
        self.SessionRegistry = SessionRegistry()
        self.UnregisteredUbcSessions = {}
        self.UnregisteredUecSessions = {}
        self.SocketRec = socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        self.SocketUbc = socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        self.SocketUec = socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        self.SocketUbc.bind((ip,port))
        self.SocketUec.bind((ip,port+2))
        
        self.SocketRec.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER, struct.pack('ii',1,config.config["rec_linger"]))

        self.SocketRec.bind((ip,port+1))
        self.SocketRec.listen()
        print("> Listening for clients on "+ip+":"+str(port))

        self.OnChannelRegistration = Events()
        self.OnInteraction = Events()  # go to devices
        self.OnEvent = Events()  # go somewhere idk
        self.OnInteraction.on_changed += devices.on_interaction

        self.counter_sessionid = 1 #start at 1 to prevent giving out session ID 0

        devices.REGISTRY.OnInteractionComplete.on_changed += self.HandleInteractionAck



    def ProcessDataRec(self,data,address):

        recmessage = rec_proto.RECMessage()

        recmessage.ParseFromString(data)

        client = None
        Sessions = self.SessionRegistry.GetAll()
        for SessionN in Sessions:
            Ses = Sessions[SessionN]
            IsClient = Ses.RecSession.IsThisMyClient(address)
            if IsClient:
                client = Ses.RecSession
                break

        if (recmessage.type != rec_proto.RECMessageType.REC_HANDSHAKE and recmessage.type != rec_proto.RECMessageType.REC_SERVER_INFO_REQUEST) and client.State != SessionState.Active:
            client.Send(rec_communication.CreateRecSessionClose(rec_proto.RECSessionClose.Reason.PROTOCOL_ERROR,"Unregistered client sent wrong packet"))
            return
        elif recmessage.type == rec_proto.RECMessageType.REC_HANDSHAKE and client.State == SessionState.Active:
            client.Send(rec_communication.CreateRecSessionClose(rec_proto.RECSessionClose.Reason.PROTOCOL_ERROR,"Registered client attempted to handshake"))
            return

        match recmessage.type:

            #TODO: verification types for password access
            case rec_proto.RECMessageType.REC_HANDSHAKE:
                if client.OnHandshake(recmessage,self.counter_sessionid):

                    ClientSession = self.SessionRegistry.Find(address)
                    ClientSession.Username = recmessage.handshake.username
                    ClientSession.RecSession.MinorVersion = recmessage.handshake.client_minor_version

                    ClientSession.RecSession.State = SessionState.Active #declare connection active

                    for session in self.SessionRegistry.GetAll().values():
                        if not session is ClientSession and session.RecSession.State == SessionState.Active:
                            client.Send(player_communication.CreateRECPlayerUpdate(session.RecSession.SessionId, session.Username, False, False))
                            session.RecSession.Send(player_communication.CreateRECPlayerUpdate(client.SessionId, ClientSession.Username, False, False))
                else:  #if we reject them, we just delete their session
                    self.SessionRegistry.Remove(self.SessionRegistry.Find(address).RecSession.SessionId)

            
            case rec_proto.RECMessageType.REC_EVENT:
                self.OnEvent.on_changed(recmessage)

            case rec_proto.RECMessageType.REC_INTERACTION:
                self.OnInteraction.on_changed(client, recmessage)

            case rec_proto.RECMessageType.REC_REGISTER_SESSION:
                ClientSession = self.SessionRegistry.Get(client.SessionId)
                ubc_id = recmessage.register_session.ubc_session_id
                
                if ubc_id in self.UnregisteredUbcSessions:
                    unreg = self.UnregisteredUbcSessions.pop(ubc_id)
                    ClientSession.UbcSession = UbcConnection(ubc_id, ClientSession.RecSession.MinorVersion, SessionState.Active, unreg.Address)

                uec_id = recmessage.register_session.uec_session_id
                if uec_id in self.UnregisteredUecSessions:
                    unreg = self.UnregisteredUecSessions.pop(uec_id)
                    ClientSession.UecSession = UecConnection(uec_id, ClientSession.RecSession.MinorVersion, SessionState.Active, unreg.Address)

            case rec_proto.RECMessageType.REC_SERVER_INFO_REQUEST: #no registration required
                player_count = 0
                sessions = self.SessionRegistry.GetAll()
                for ses in sessions:
                    ses = sessions[ses]
                    if ses.RecSession != None:
                        if ses.RecSession.State != SessionState.Active: 
                            continue
                    else:
                        continue

                    if ses.UbcSession != None:
                        if ses.UbcSession.State != SessionState.Active:
                            continue
                    else:
                        continue

                    #TODO: UEC
                    player_count += 1

                msg = rec_communication.RecServerInfo(player_count)
                client.Send(msg)

    def HandleInteractionAck(self,client,id,valid,reason):
        msg = rec_communication.CreateRecInteractionAck(id,valid,reason)

        client.Send(msg)

    def ProcessDataUBC(self,data,address):
        Heartbeat = common_proto.Heartbeat()

        DisconnectUBC = False

        try: 
            Heartbeat.ParseFromString(data)
        except message.DecodeError:
            print(f"> Invalid or malformed packet sent to UBC from {address}")
            DisconnectUBC = True

        #add response time
        Heartbeat.response_timestamp = int(time.time() * 1000) # *1000 for miliseconds

        if Heartbeat.session_id == 0:
            existing = None
            for ses_id, unreg in self.UnregisteredUbcSessions.items():
                if unreg.Address == address:
                    existing = unreg
                    break
            
            if existing:
                
                if DisconnectUBC:
                    self.UnregisteredUbcSessions.pop(ses_id)
                    return

                existing.LastHeartbeatTime = time.time()
                Heartbeat.session_id = existing.SessionId
            else:

                if DisconnectUBC:
                    return

                new_id = self.counter_sessionid
                self.counter_sessionid += 1
                self.UnregisteredUbcSessions[new_id] = UnregisteredConnection(address, new_id)
                Heartbeat.session_id = new_id
                
                any_msg = any.Any()
                any_msg.Pack(Heartbeat)

            self.SocketUbc.sendto(any_msg.SerializeToString(),address)
        else:
            if Heartbeat.session_id in self.UnregisteredUbcSessions:
                self.UnregisteredUbcSessions[Heartbeat.session_id].LastHeartbeatTime = time.time()

                any_msg = any.Any()
                any_msg.Pack(Heartbeat)

                self.SocketUbc.sendto(any_msg.SerializeToString(),address)
                return

            Session = self.SessionRegistry.FindByUbcId(Heartbeat.session_id)
            if Session == None:
                print(f"> Client specified a session Id {Heartbeat.session_id} on UBC while no such session exists")
            else:
                
                if DisconnectUBC:
                    self.SessionRegistry.Remove(Session.RecSession.SessionId)
                    return
                
                Session.UbcSession.LastHeartbeatTime = time.time()

                any_msg = any.Any()
                any_msg.Pack(Heartbeat)

                Session.UbcSession.Send(any_msg)
        

    def BroadcastUBC(self,tick_context):
        clients = []
        for ses in list(self.SessionRegistry.GetAll().values()):
            ubc = ses.UbcSession
            if ubc and ubc.State == SessionState.Active:
                clients.append(ubc)

        #Send all device states for new clients
        new_clients = [c for c in clients if c.NeedsSync]
        if new_clients:
            snapshot = [ubc_communication.CreatePayloadFromDevice(d)
                        for d in devices.REGISTRY.get_devices()]
            for client in new_clients:
                for payload in snapshot:
                    client.Send(ubc_communication.CreateMessage(client.SessionId, tick_context.TickIndex, [payload]))
                client.NeedsSync = False

        #Normal dirty updates
        dirty = devices.REGISTRY.get_dirty_devices()
        if not dirty:
            return

        payloads = []
        for device in dirty:
            payloads.append(ubc_communication.CreatePayloadFromDevice(device))
            device.clear_dirty()

        for client in clients:
            client.Send(ubc_communication.CreateMessage(client.SessionId, tick_context.TickIndex, payloads))

    def ProcessDataUEC(self, data, address):
        Session = self.SessionRegistry.FindByUecId(data.session_id)
        if Session == None:
            print(f"> Client specified a session Id {data.session_id} on UEC while no such session exists")
            return
        match data.event_type:
            case 0x00000100:
                move = ext_player_proto.UECPlayerMove.FromString(data.payload)
                print(f"player move from {data.session_id}: {move}")

                for session in self.SessionRegistry.GetAll().values():
                    if not session is Session and session.RecSession.State == SessionState.Active:
                        session.UecSession.Send(player_communication.UECPlayerUpdateFromMove(session.UecSession.SessionId, Session.RecSession.SessionId, move))
        pass

    def ProcessHeartbeatUEC(self,Heartbeat,address):
        DisconnectUEC = False

        #add response time
        Heartbeat.response_timestamp = int(time.time() * 1000) # *1000 for miliseconds

        if Heartbeat.session_id == 0:
            existing = None
            for ses_id, unreg in self.UnregisteredUecSessions.items():
                if unreg.Address == address:
                    existing = unreg
                    break
            
            if existing:
                
                if DisconnectUEC:
                    self.UnregisteredUecSessions.pop(ses_id)
                    return

                existing.LastHeartbeatTime = time.time()
                Heartbeat.session_id = existing.SessionId
            else:

                if DisconnectUEC:
                    return

                new_id = self.counter_sessionid
                self.counter_sessionid += 1
                self.UnregisteredUecSessions[new_id] = UnregisteredConnection(address, new_id)
                Heartbeat.session_id = new_id
                
            any_msg = any.Any()
            any_msg.Pack(Heartbeat)

            self.SocketUec.sendto(any_msg.SerializeToString(),address)
        else:
            if Heartbeat.session_id in self.UnregisteredUecSessions:
                self.UnregisteredUecSessions[Heartbeat.session_id].LastHeartbeatTime = time.time()

                any_msg = any.Any()
                any_msg.Pack(Heartbeat)

                self.SocketUec.sendto(any_msg.SerializeToString(),address)
                return

            Session = self.SessionRegistry.FindByUecId(Heartbeat.session_id)
            if Session == None:
                print(f"> Client specified a session Id {Heartbeat.session_id} on UEC while no such session exists")
            else:
                
                if DisconnectUEC:
                    self.SessionRegistry.Remove(Session.RecSession.SessionId)
                    return
                
                Session.UecSession.LastHeartbeatTime = time.time()

                any_msg = any.Any()
                any_msg.Pack(Heartbeat)

                Session.UecSession.Send(any_msg)
        
    def Process(self):
        #REC
        conn, addr = self.SocketRec.accept()

        #i dont like how i did this but it works
        def ConnectionManager(connection,address):
            with connection:
                #create a session and rec connection, and register that with session manager
                print("servicing new connection") #TODO: this is a temporary print, we can remove this later

                rec_connection = RecConnection(ClientAddress=address,Client=connection,SessionId=self.counter_sessionid) # we will edit all of this later when we handshake
                self.counter_sessionid += 1 #this will never decrease
                user_session = Session(rec_connection)
                self.SessionRegistry.Add(user_session)


                #receive data and process
                while connection._closed == False:
                    try:
                        try:
                            data = connection.recv(1048)
                        except:
                            connection.close()

                        if not data:
                            connection.close()

                        self.ProcessDataRec(data,address)
                    except ConnectionResetError:
                        print("Remote host forcibly closed connection")
                        connection.close()
                
                self.SessionRegistry.Remove(rec_connection.SessionId)


        threading.Thread(target=ConnectionManager,args=(conn,addr)).start()     

    def ProcessUBC(self):
        data,addr = self.SocketUbc.recvfrom(1024)
        self.ProcessDataUBC(data,addr)
        
    def ProcessUEC(self):
        data,addr = self.SocketUec.recvfrom(1024)
        print(addr)
        anymsg = any.Any.FromString(data)
        print(anymsg.TypeName())
        hb = common_proto.Heartbeat()
        if anymsg.Unpack(hb):
            self.ProcessHeartbeatUEC(hb,addr)
            return
            
        uecmsg = uec_proto.UECMessage()
        if anymsg.Unpack(uecmsg):
            self.ProcessDataUEC(uecmsg, addr)
            return

    def Process_NoYield(self):

        now = time.time()
        # REC Timeouts
        Sessions = self.SessionRegistry.GetAll()
        for SessionN in list(Sessions.keys()):
            Ses = Sessions[SessionN]

            if Ses.RecSession.State == SessionState.Connecting:
                if now-Ses.RecSession.CreationTime >= config.config["pre_verification_time"]:
                    Ses.RecSession.Send(rec_communication.CreateRecSessionClose(rec_proto.RECSessionClose.Reason.TIMEOUT,"Exceeded pre-verifcation timeout threshold."))
                    Ses.RecSession.Client.shutdown(1)
                    Ses.RecSession.Client.close()
                    self.SessionRegistry.Remove(Ses.RecSession.SessionId)

            if Ses.UbcSession:
                if now - Ses.UbcSession.LastHeartbeatTime >= config.config["heartbeat_timeout"]:
                    print(f"> timeout for {Ses.Username}")
                    Ses.UbcSession = None

        for ses_id in list(self.UnregisteredUbcSessions.keys()):
            unreg = self.UnregisteredUbcSessions[ses_id]
            if now - unreg.LastHeartbeatTime >= config.config["heartbeat_timeout"]:
                print(f"> timeout for {ses_id} ")
                self.UnregisteredUbcSessions.pop(ses_id)

        time.sleep(0.1) #i see zero reason to be waiting a whole second for this


    def CloseServer(self,reason:str):

        self.SocketRec.close()
        self.SocketUbc.close()
        self.SocketUec.close()

class SessionState(Enum):
    Connecting = 0,
    Active = 1,
    Closed = 2,


class Connection:
    def __init__(self,SessionId:np.uint32,MinorVersion:np.uint32,State:SessionState,ClientAddress:tuple):
        self.SessionId = SessionId
        self.MinorVersion = MinorVersion
        self.State = State
        self.ClientAddress = ClientAddress #ip:port
        self.LastHeartbeatTime = time.time()

        self.OnMessage = Events()
        self.OnConnection = Events()
        self.OnClose = Events()

    def IsThisMyClient(self,ClientAddress:tuple):
        return self.ClientAddress[0] == ClientAddress[0] and self.ClientAddress[1] == ClientAddress[1]

    def Send(self,message):
        pass

class UbcConnection(Connection):
    def __init__(self,SessionId:np.uint32,MinorVersion:np.uint32,State:SessionState,ClientAddress:tuple):
        super().__init__(SessionId,MinorVersion,State,ClientAddress)
        self.NeedsSync = True

    def Subscribe(connection:Connection):
        pass

    def Unsubscribe(connection:Connection):
        pass

    def Send(self,message):
        SESSION_MANAGER.SocketUbc.sendto(message.SerializeToString(),self.ClientAddress)

class UecConnection(Connection):
    def __init__(self,SessionId:np.uint32,MinorVersion:np.uint32,State:SessionState,ClientAddress:tuple):
        super().__init__(SessionId,MinorVersion,State,ClientAddress)

    def Send(self,message):
        SESSION_MANAGER.SocketUec.sendto(message.SerializeToString(),self.ClientAddress)

class RecConnection(Connection): 
    def __init__(self,Client,SessionId:np.uint32=-1,MinorVersion:np.uint32=-1,State:SessionState=SessionState.Connecting,ClientAddress:tuple=None):
        super().__init__(SessionId,MinorVersion,State,ClientAddress)

        self.Client = Client #we have to have this because tcp is special i guess
        self.CreationTime = time.time()

    def OnHandshake(self, message, session_id):
        Status, msg = rec_communication.RecHandshake(message, session_id)#temporary magic number
        
        self.Send(msg)
        return Status == RecStatus.OK
    
    def Send(self,message):
        if not self.Client._closed:
            self.Client.send(message.SerializeToString())

class UnregisteredConnection:
    def __init__(self, address: tuple, session_id: int):
        self.Address = address
        self.SessionId = session_id
        self.LastHeartbeatTime = time.time()

class Session:
    def __init__(self,RecSession:RecConnection,UbcSession:UbcConnection=None,UecSession:UecConnection=None,Username:str="Test"):
        self.RecSession = RecSession
        self.UbcSession = UbcSession
        self.UecSession = UecSession
        self.Username = Username

    def IsThisMyClient(self,ClientAddress:tuple):
        if self.RecSession != None:
            if self.RecSession.IsThisMyClient(ClientAddress):
                return True, self.RecSession
        
        if self.UbcSession != None:
            if self.UbcSession.IsThisMyClient(ClientAddress):
                return True, self.UbcSession
        
        if self.UecSession != None:
            if self.UecSession.IsThisMyClient(ClientAddress):
                return True, self.UecSession
            
        return False, None

    

class SessionRegistry:
    def __init__(self):
        self.sessions = {}

    def Get(self,sessionId:np.uint32):
        try:
            return self.sessions[sessionId] 
        except:
            return None

    def GetAll(self):
        return self.sessions

    def Add(self,session:Session):
        self.sessions[session.RecSession.SessionId] = session

    def Remove(self,sessionId:np.uint32):
        self.sessions.pop(sessionId)

    def Find(self,address:tuple):
        for v in self.sessions:
            IsSession, Session = self.sessions[v].IsThisMyClient(address)

            if IsSession:
                return self.sessions[v]
    
    def FindByUbcId(self, ubc_id: int):
        for ses_id in self.sessions:
            ses = self.sessions[ses_id]
            if ses.UbcSession and ses.UbcSession.SessionId == ubc_id:
                return ses
        return None
    def FindByUecId(self, ubc_id: int):
        for ses_id in self.sessions:
            ses = self.sessions[ses_id]
            if ses.UecSession and ses.UecSession.SessionId == ubc_id:
                return ses
        return None
            
SESSION_MANAGER = None
