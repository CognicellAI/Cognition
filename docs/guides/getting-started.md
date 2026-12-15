# Getting Started

Run one Agent locally, send a message, then continue the same conversation
from your application. The [README quick start](https://github.com/CognicellAI/Cognition#quick-start)
contains the same setup commands.

## Start the server and send a message

--8<-- "README.md:quickstart"

`/ready` should return `{"ready":true}`. The first POST creates a reusable
Agent called `hello`. The second binds a new session to that Agent. Save the
session ID. The last request starts one run and streams its events until
`event: done` on success.

The host-local execution flag lets the Agent run commands on your machine.
Use a trusted development workspace and an isolated [sandbox](../concepts/sandboxes/index.md)
before accepting untrusted input. For a different model or endpoint, update
both the provider configuration and its [deployment binding](configuration.md#provider-bindings).

## Continue the conversation

Send another message with the same session ID after the run finishes. Create a
new session with `{"agent_name":"hello"}` for a separate conversation. You only
need to provision the Agent once in the same scope.

```sh
curl -fsSN "http://127.0.0.1:8000/sessions/$session_id/messages" \
  -H 'Content-Type: application/json' \
  -H 'Accept: text/event-stream' \
  -d '{"content":"Translate your greeting into Spanish."}'

curl -fsS "http://127.0.0.1:8000/sessions/$session_id/messages" | jq .
```

## Read the stream in your application

In a native [Server-Sent Events stream](api-reference.md#sse-event-types),
`event:` gives the event type and `data:` carries JSON. A network chunk may
contain part of an event or several events. Append `token` content as it
arrives. The final `done` event includes the assistant message, so appending
that text again can duplicate the answer. Inspect `error` and `interrupt` even
when HTTP returned `200`.

### Python

Save this as `chat.py` and run `uv run --no-project --with httpx-sse python chat.py "$session_id"`
in the terminal where you saved the session ID.

```python
import sys

import httpx
from httpx_sse import connect_sse


def send(session_id: str, content: str) -> None:
    url = f"http://127.0.0.1:8000/sessions/{session_id}/messages"
    with httpx.Client(timeout=120) as client:
        with connect_sse(client, "POST", url, json={"content": content}) as source:
            source.response.raise_for_status()
            for event in source.iter_sse():
                if event.event == "token":
                    print(event.json()["content"], end="", flush=True)
                elif event.event == "done":
                    print()
                    return
                elif event.event in ("error", "interrupt"):
                    raise RuntimeError(f"{event.event}: {event.data}")
    raise RuntimeError("Stream closed before completion")


send(sys.argv[1], "Summarize our conversation.")
```

### TypeScript

Save this as `chat.mts` and run `node chat.mts "$session_id"` with Node.js 24.
This example reads Cognition's native single-line JSON events.

```typescript
async function send(sessionId: string, content: string) {
  const url = `http://127.0.0.1:8000/sessions/${sessionId}/messages`
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ content }),
  })
  if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`)

  let buffer = ""
  for await (const chunk of response.body.pipeThrough(new TextDecoderStream())) {
    const frames = (buffer + chunk).split(/\r?\n\r?\n/)
    buffer = frames.pop() ?? ""
    for (const frame of frames) {
      const type = /^event: *(.*)$/m.exec(frame)?.[1]
      const data = /^data: *(.*)$/m.exec(frame)?.[1]
      if (type === "token" && data) process.stdout.write(JSON.parse(data).content)
      if (type === "done") {
        process.stdout.write("\n")
        return
      }
      if (type === "error" || type === "interrupt") throw new Error(`${type}: ${data}`)
    }
  }
  throw new Error("Stream closed before completion")
}

await send(process.argv[2], "Summarize our conversation.")
```

## Troubleshoot a first turn

| Symptom | What to check |
| --- | --- |
| `/ready` returns `503` | Check the configured storage backend and artifact store. |
| Session creation returns `422` | Supply `agent_name`. Check `GET /agents` in the same scope for a `primary` or `all` Agent. |
| Provider binding unavailable | Compare the provider ID, model, endpoint, credential variable name and trusted scope with the deployment grant. |
| `interrupt` | Handle the [approval request](api-reference.md#post-sessionssession_idresume) before sending another message. |
| The connection closes early | Inspect [runs and retained events](api-reference.md#runs-and-events) before retrying. Resending a message can start another run. |

## Connect your application

Keep the native API behind a trusted service. Authenticate the caller, discard
caller-supplied scope headers, and inject [scope values](../concepts/security.md)
from verified identity. Use the same scope for provisioning, sessions and
follow-up reads. Keep provider credentials on the server.

- [Add MCP servers, Skills or subagents](extending-agents.md)
- [Expose the Agent through A2A](a2a.md)
- [Deploy a shared runtime](deployment.md)
