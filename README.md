# easymon — A system monitor for humans

![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
![Platform: macOS](https://img.shields.io/badge/platform-macOS-lightgrey)

`easymon` is a terminal system monitor that explains your Mac in plain English.

Unlike tools that assume you already know system internals, easymon explains what numbers mean so you can decide what to do next.

## Why easymon is different from htop

- `htop` is great for raw process data, but it expects technical interpretation.
- `easymon` translates metrics into plain-English explanations.
- `easymon` highlights macOS-specific signals people actually ask about:
  - Memory pressure breakdown
  - Purgeable storage
  - Human-friendly summaries of CPU, memory, disk, and activity

## Install

### Homebrew

```bash
brew tap rbafna1978/easymon
brew install easymon
```

### pip

```bash
pip install easymon
```

### curl

```bash
curl -fsSL https://raw.githubusercontent.com/rbafna1978/easymon/main/install.sh | bash
```

## Usage

```bash
easymon
```

## Keybindings

- `q` quit
- `r` refresh

## easymon vs htop vs Activity Monitor

| Feature | easymon | htop | Activity Monitor |
|---|---|---|---|
| Terminal-first workflow | Yes, built for terminal users who want quick status and interpretation | Yes, process-focused dashboard | No, GUI app |
| Plain-English explanations | Yes, explains what metrics mean in everyday language | No, mostly raw counters and process stats | Limited, mostly labels without interpretation |
| Purgeable storage visibility | Yes, shows purgeable storage so macOS disk usage makes sense | No built-in purgeable storage view | Not clearly surfaced as a first-class metric |
| Memory pressure breakdown | Yes, practical breakdown tailored to macOS memory behavior | No direct memory pressure explanation | Shows memory pressure graph, less terminal-friendly context |
| Top processes | Yes, includes process hotspots | Yes, detailed process controls | Yes, sortable process table |
| Best for non-experts | Yes, designed for clarity first | No, better for advanced users | Medium, visual but less explanatory |

## Development

Repository placeholder examples intentionally use your account:

- Project URL: `https://github.com/rbafna1978/easymon`
- Formula tap URL: `https://github.com/rbafna1978/homebrew-easymon`

## License

MIT © 2026 Rishit Bafna
