# HoloStark TODO

## Voice activation

- [ ] Implement wake word detection with a dedicated local model for “Jarvis” / «Джарвис». Give the detector a streaming PCM interface and a configurable threshold. Keep a short in-memory pre-roll so the start of the command survives activation. Require speaker verification for every command, including follow-ups and interruptions, before sending audio to ASR. A wake match alone grants no permission.
- [ ] Benchmark missed activations, false activations per hour, activation latency and CPU use with consented samples, room noise and assistant playback. Include a different speaker following a valid wake word.
