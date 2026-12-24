/** WebSocket 传输层：自动重连、断线期间待发队列、连接态通知 */
import type { ClientMessage, ServerMessage } from "./protocol";

export interface SocketCallbacks {
  onMessage: (message: ServerMessage) => void;
  onStatus: (connected: boolean) => void;
}

export function createSocket({ onMessage, onStatus }: SocketCallbacks) {
  const url = `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/ws`;
  const pending: string[] = [];
  let socket: WebSocket;
  let delay = 500;

  function connect(): void {
    socket = new WebSocket(url);
    socket.addEventListener("open", () => {
      delay = 500;
      onStatus(true);
      for (const data of pending.splice(0)) socket.send(data);
    });
    socket.addEventListener("message", (event) => onMessage(JSON.parse(event.data)));
    socket.addEventListener("close", () => {
      onStatus(false);
      window.setTimeout(connect, delay);
      delay = Math.min(delay * 2, 5000);
    });
  }

  connect();

  return {
    send(message: ClientMessage): void {
      const data = JSON.stringify(message);
      if (socket.readyState === WebSocket.OPEN) socket.send(data);
      else pending.push(data);
    },
  };
}
