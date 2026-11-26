import type { WebSocketMessage } from "./types";
import { normaliseBackendUrl } from "./backendUrl";
import { setWebSocketConnected } from "../state/performanceInstrumentation";

export type WebSocketHandlers = {
  onMessage: (message: WebSocketMessage) => void;
  onConnectionStatus: (status: "connecting" | "connected" | "disconnected" | "reconnecting") => void;
  onError?: (message: string) => void;
};

export class SnapshotWebSocket {
  private socket: WebSocket | null = null;
  private stopped = false;
  private reconnectTimer: number | null = null;
  private lastErrorAt = 0;
  private reconnectAttempt = 0;

  constructor(
    private readonly baseUrl: string,
    private readonly handlers: WebSocketHandlers
  ) {}

  start(): void {
    this.stopped = false;
    this.reconnectAttempt = 0;
    this.open();
  }

  stop(): void {
    this.stopped = true;
    this.reconnectAttempt = 0;
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    const current = this.socket;
    this.socket = null;
    current?.close();
    setWebSocketConnected(false);
  }

  private open(): void {
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.handlers.onConnectionStatus(this.socket || this.reconnectAttempt > 0 ? "reconnecting" : "connecting");
    const url = toWebSocketUrl(this.baseUrl);
    const socket = new WebSocket(`${url}/ws`);
    this.socket = socket;
    socket.onopen = () => {
      if (this.socket !== socket) {
        return;
      }
      this.reconnectAttempt = 0;
      setWebSocketConnected(true);
      this.handlers.onConnectionStatus("connected");
    };
    socket.onmessage = (event) => {
      if (this.socket !== socket) {
        return;
      }
      try {
        const message = JSON.parse(event.data) as WebSocketMessage;
        this.handlers.onMessage(message);
      } catch (error) {
        this.notifyError(`Invalid backend WebSocket payload: ${error instanceof Error ? error.message : String(error)}`);
      }
    };
    socket.onclose = () => {
      if (this.socket !== socket) {
        return;
      }
      this.socket = null;
      setWebSocketConnected(false);
      this.handlers.onConnectionStatus("disconnected");
      if (!this.stopped) {
        const delayMs = Math.min(5000, 1000 * Math.pow(2, this.reconnectAttempt));
        this.reconnectAttempt += 1;
        this.reconnectTimer = window.setTimeout(() => this.open(), delayMs);
      }
    };
    socket.onerror = () => {
      if (this.socket !== socket) {
        return;
      }
      this.notifyError(`Backend WebSocket unreachable at ${url}/ws`);
      socket.close();
    };
  }

  private notifyError(message: string): void {
    const now = Date.now();
    if (now - this.lastErrorAt < 5000) {
      return;
    }
    this.lastErrorAt = now;
    this.handlers.onError?.(message);
  }
}

function toWebSocketUrl(baseUrl: string): string {
  const url = normaliseBackendUrl(baseUrl);
  return url.replace(/^http:/, "ws:").replace(/^https:/, "wss:");
}
