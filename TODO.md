# HoloStark TODO

## Voice activation

- [x] Run [Jarvis v2](docs/live-voice.md#microphone-settings) locally through the streaming audio.cpp interface with a configurable threshold and buffered speech onset.
- [x] Verify each spoken command before transcription, including interruptions. A wake match alone grants no permission.
- [ ] Benchmark missed activations, false activations per hour, activation latency and CPU use with consented samples, room noise and assistant playback. Include a different speaker following a valid wake word.
