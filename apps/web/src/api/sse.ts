import { getStoredAccessToken, tryRefreshAccessToken } from './client';

export interface SseMessage {
  event: string;
  data: string;
}

/**
 * Consume Server-Sent Events via fetch() + ReadableStream so the Bearer JWT
 * stays in the Authorization header and never appears in URL query strings.
 */
export async function streamSse(
  url: string,
  {
    signal,
    onMessage,
    onError,
  }: {
    signal: AbortSignal;
    onMessage: (msg: SseMessage) => void;
    onError?: (err: Error) => void;
  },
): Promise<void> {
  try {
    let token = getStoredAccessToken();
    let resp = await fetch(url, {
      method: 'GET',
      headers: {
        Accept: 'text/event-stream',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      signal,
    });
    if (resp.status === 401) {
      token = await tryRefreshAccessToken();
      if (token) {
        resp = await fetch(url, {
          method: 'GET',
          headers: {
            Accept: 'text/event-stream',
            Authorization: `Bearer ${token}`,
          },
          signal,
        });
      }
    }
    if (!resp.ok || !resp.body) {
      throw new Error(`SSE stream failed with HTTP ${resp.status}`);
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let sawTerminal = false;
    while (!signal.aborted) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n');
      let boundary = buffer.indexOf('\n\n');
      while (boundary !== -1) {
        const block = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        let eventName = 'message';
        const dataLines: string[] = [];
        for (const line of block.split('\n')) {
          if (!line || line.startsWith(':')) continue;
          if (line.startsWith('event:')) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith('data:')) {
            dataLines.push(line.slice(5).trimStart());
          }
        }
        if (dataLines.length > 0) {
          if (eventName === 'run_finished') sawTerminal = true;
          onMessage({ event: eventName, data: dataLines.join('\n') });
        }
        boundary = buffer.indexOf('\n\n');
      }
    }
    if (!signal.aborted && !sawTerminal && onError) {
      onError(new Error('SSE stream ended before run reached a terminal state.'));
    }
  } catch (err) {
    if (!signal.aborted && onError) {
      onError(err instanceof Error ? err : new Error(String(err)));
    }
  }
}
