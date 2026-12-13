import { io } from 'socket.io-client';

// ``autoConnect`` is disabled so the provider can register listeners before
// the handshake completes; otherwise the server's initial ``state:init`` push
// could race ahead of the socket handlers.
//
// ``withCredentials`` carries the HttpOnly login cookie through the handshake:
// the server refuses the connection outright when it is missing or expired.
export const socket = io({
  transports: ['websocket', 'polling'],
  autoConnect: false,
  withCredentials: true,
});
