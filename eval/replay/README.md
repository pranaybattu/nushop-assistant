# Model replay

Replay keys depend on the model, prompt version and request. Earlier prompt fixtures are intentionally not shipped as evidence for the current prompt. Use the default offline rules evaluation without a key, or use `--live` with a key to record fresh responses to the bundled synthetic fixtures. A replay miss invalidates a replay run. Do not record real shopper traffic here.
