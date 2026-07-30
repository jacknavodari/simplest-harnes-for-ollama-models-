# Ollama Agent (Windows)

A simple harness that reads AGENT.md as instructions and runs an Ollama chat loop.

## Setup

1. Install Python 3.8+: https://www.python.org/downloads/
   - Check "Add Python to PATH" during install
2. Install Ollama: https://ollama.com/download/windows
3. Pull a model: open CMD and run `ollama pull llama3`

## Usage

Double-click `agent.bat` or run in terminal:

```
python agent.py
```

Then pick a model from the list and start chatting.

## Commands

- `reload` — re-reads AGENT.md without restarting
- `quit` — exits

## Files

- `AGENT.md` — your instructions (edit this)
- `agent.py` — the harness
- `agent.bat` — Windows launcher
