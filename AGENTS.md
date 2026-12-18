# Parallel work in HoloStark

For complex TTS tasks, use up to three subagents for independent work. Assign
separate files to each writer. Use `audio-evaluator` for listening and voice
comparisons, `experimenter` for benchmark design and analysis, and `engineer`
for implementation as needed. The primary agent checks the combined result.

Only the primary agent starts or stops GPU workloads, including training,
synthesis, GPU-backed evaluation and requests that trigger them. Subagents
can inspect existing artifacts and run CPU checks within their assignments.
