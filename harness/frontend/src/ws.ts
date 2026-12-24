/** WebSocket 传输层：自动重连、连接态通知。不缓存未发出的消息，恢复动作由 init_state 驱动 */
import type { ClientMessage, ServerMessage } from "./protocol";

export interface SocketCallbacks {
  onMessage: (message: ServerMessage) => void;
  onStatus: (connected: boolean) => void;
}

export function createSocket({ onMessage, onStatus }: SocketCallbacks) {
  const url = `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/ws`;
  let socket: WebSocket;
  let delay = 500;

  function connect(): void {
    socket = new WebSocket(url);
    socket.addEventListener("open", () => {
      delay = 500;
      onStatus(true);
    });
    socket.addEventListener("message", (event) => onMessage(JSON.parse(event.data)));
    socket.addEventListener("close", () => {
      onStatus(false);
      window.setTimeout(connect, delay);
      delay = Math.min(delay * 2, 5000);
    });
  }

  connect();

  const isOpen = () => socket.readyState === WebSocket.OPEN;

  return {
    isOpen,
    /** 连接未就绪时丢弃并返回 false */
    send(message: ClientMessage): boolean {
      if (!isOpen()) return false;
      socket.send(JSON.stringify(message));
      return true;
    },
  };
}
