# Connect a speech service

HoloStark can read replies aloud using a service you run yourself or a hosted API. The base install includes the HTTP client. The service owns the model, voice assets, hardware and process lifecycle. The agent SDK, board and typed conversations work without a speech service.

## Quick start

1. Choose a speech endpoint and check its model ID, voice ID and PCM sample rate.
2. Copy the `voice.tts` block from [the example](../configs/speech.example.yaml) into your local console YAML. If you already have a `voice` section, add `tts` under it. Keep the existing harness and other settings.
3. Restart the console with `holostark run --no-mic --config configs/console.local.yaml`. Omit `--no-mic` to keep microphone input available.
4. Choose the voice in the speaker menu and type a short message. Select **Off** to return to text. The browser remembers the last confirmed choice.

Leave out `voice.tts` or set it to `null` to omit the HTTP client. Trusted [speech plugins](holostark.md#add-a-provider) can register additional choices independently. With no speech providers, the console hides the speaker controls.

## OpenAI-compatible speech

Use the service's API root including any version prefix. The client calls [`POST /audio/speech`](https://developers.openai.com/api/reference/resources/audio/subresources/speech/methods/create) with `model`, `voice`, `input` and `response_format: pcm`. An optional `api_key: "${TTS_API_KEY}"` selects bearer authentication. Set the named variable in the environment of the server process.

- `stream_format: audio` (default) consumes raw mono PCM16 little-endian bytes. The sample rate tells the player how to interpret the service's audio. Use a rate from 8,000 to 96,000 Hz. A different rate changes playback speed.
- `stream_format: sse` requests server-sent events. Each `speech.audio.delta` contains base64 PCM in `audio`. End with `speech.audio.done`. This is useful for an existing audio.cpp endpoint. Set the rate to match its output, for example 44100.

Chat Completions alone does not provide speech synthesis. Check that the selected server implements the speech route. Choose a plugin for a different protocol or for compressed audio.

## ElevenLabs

```yaml
voice:
  tts:
    provider: elevenlabs
    base_url: https://api.elevenlabs.io/v1
    label: My narrator
    api_key: "${ELEVENLABS_API_KEY}"
    model: your-model-id
    voice: your-voice-id
    sample_rate: 24000
```

Set `ELEVENLABS_API_KEY` outside the YAML and replace both IDs. This uses the [streaming speech endpoint](https://elevenlabs.io/docs/api-reference/text-to-speech/stream) with `xi-api-key` and `output_format=pcm_24000`. Select a PCM rate supported by your provider and plan.

## Data flow and failure handling

The browser sees provider IDs and labels. Keep secrets out of both. The client sends spoken answer segments and any spoken cues to the chosen service. **Warm up voice** sends a short test phrase and can incur a charge. The HTTP client makes no synthesis calls during startup, device discovery or status checks. Installed plugins may opt into preparing fixed phrases through `speech.preload_cues: true`.

A failed synthesis leaves the text answer available. A speech factory that fails when a chat opens starts the chat with audio off. A failed switch keeps the previous selection. HoloStark never retries with a different provider. Keep credentials and personal configuration in local files excluded from version control.

## Moving from the bundled runtime

The earlier [Voice Lab and setup guide](https://github.com/xpatronum/holostark/blob/bccd33c3abde8a2bf54fe1e75ae2ebbee1b7c80c/docs/drama3.md) remain available in Git history. Use that revision in a separate environment if you need the native runtime or its evaluation tools. Keep existing service units pointed at that environment.

The console no longer installs, starts or stops a synthesis server. Existing weights and service files stay on disk. Replace `HOLOSTARK_DRAMA3_BASE_URL`, `HOLOSTARK_DRAMA3_MODEL` and `HOLOSTARK_DRAMA3_VOICE` with `voice.tts.base_url`, `model` and `voice`. Use `provider: openai_compatible`, the matching sample rate and `stream_format: sse` for the previous streaming gateway. If a key is required, use `api_key: "${HOLOSTARK_DRAMA3_API_KEY}"`.

The old `[tts]` extra remains an empty compatibility alias. Retired commands include `holostark run lab`, `holostark setup tts` and `holostark service lab`.
