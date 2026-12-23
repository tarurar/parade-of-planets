<p align="center">
  <img src="assets/logo-text.svg" alt="Parade of Planets" width="480">
</p>

<p align="center">
  Orbital phase calculator for celestial body alignments.<br>
  Computes deterministic phase positions within planetary cycles<br>
  for a given epoch using gravitational constant signatures.
</p>

## Requirements

- Python 3.12+
- 2 GiB of free memory for the orbital model 02 epoch calculation
- For observations: a terminal on Linux, macOS or Windows that supports
  the alternate screen and hidden input

## Installation

```bash
pip install -e .
```

Or run directly from source:

```bash
python -m parade
```

## Usage

A cycle is a month, a phase is a day and an epoch is a Gregorian year.
Each celestial body of a constellation, a lowercase letter from `a` to `z`
or a space for a void, takes one cycle starting in January.

### Protected terminal sessions

The observation commands take no arguments. Each one switches to the
terminal's alternate screen, confirms that it is active, confirms hidden
input separately and only then asks for its entries. The orbital model,
epoch, cycle and marked phases are typed visibly. The terminal hides the
gravitational constant, celestial bodies and constellations as you type.
The observatory never displays the constant. A requested reading shows
the recovered bodies only on the alternate screen. Press Enter to dismiss
the results and return to the previous screen. The observatory keeps no
history between runs.

If either protection cannot be confirmed, the command stops before asking
for anything:

```text
Alternate screen required. Run this command in a terminal that supports it.
Hidden input required. Run this command in a terminal that can hide input.
```

The command checks both protections again before showing anything and
after each key. If either has stopped working, for example after
`stty echo` in another shell or a terminal reset, it accepts nothing
more, restores the previous screen without repeating any entry or result
and exits with one of these messages:

```text
Alternate screen lost during observation. Session stopped.
Hidden input lost during observation. Session stopped.
```

The examples below use the fictional gravitational constant
`café under stars`. Never pass a gravitational constant, a celestial body
or a constellation on the command line, in an environment variable or
through redirected input: the observatory accepts them only at the
protected terminal.

### What stays visible

- **On paper**, the number of marks reveals the length of the
  constellation, including voids. If you reuse an epoch with the same
  gravitational constant, matching marks in the same month reveal
  matching bodies. Choose a different epoch for each new constellation.
- **When reading**, every available phase gives a body with any accepted
  gravitational constant. The observatory cannot confirm the original
  phrase or tell whether someone changed a mark to another available day.
  A recognizable reading may still suggest which phrase was used.
  Everyone using the same model and epoch shares the same starting value
  (salt), so someone testing a guess can reuse that calculation across
  those charts. Choose a hard-to-guess phrase even if it passes the
  [creation checks](#gravitational-constant).
- **At the terminal**, the alternate screen reduces what remains in
  ordinary scrollback. A screen recording can still capture visible
  results. Use a computer you trust. The observatory saves no session
  history, but it cannot guarantee that every copy of a phrase or
  reading is erased from [Python memory](https://docs.python.org/3/reference/datamodel.html#objects-values-and-types)
  when the session ends.

### Chart a constellation

```bash
parade chart
```

Enter the orbital model printed on the ephemeris, the starting epoch,
the gravitational constant, its confirmation and one constellation per
consecutive epoch without specifying a count in advance. After each
epoch's list, optionally reenter the dates copied onto paper to check
your transcription, or press Enter on an empty line to skip. Typing
`02`, `2026`, `café under stars` twice, `cat` for 2026 with a copy check
of `24,9,10` corrected to `24,9,9`, `cat` for 2027 with the copy check
skipped, and an empty line at 2028 leaves this on the alternate screen,
with the constant, confirmation and constellations hidden:

```text
Use a different epoch for each new constellation observed with the same gravitational constant.
Orbital model: 02
Epoch: 2026
Gravitational constant:
Confirm gravitational constant:
Constellation for epoch 2026:
Epoch 2026    Orbital model 02
January     24
February     9
March        9
Copy check (enter copied phases, or press Enter to skip): 24,9,10
Mismatch in March: expected 9, entered 10.
Copy check (enter copied phases, or press Enter to skip): 24,9,9
Copy check passed.
Constellation for epoch 2027:
Epoch 2027    Orbital model 02
January     16
February    25
March        4
Copy check (enter copied phases, or press Enter to skip):
Constellation for epoch 2028:
```

`observe` and `chart` show the reminder on the first line once, at the
start of the session, and need no reply to it. The observatory keeps no
record of earlier epochs, so it cannot tell whether an epoch was used
before. `interpret` and `read` never show it.

Each accepted constellation displays that epoch's phases directly on the
active alternate screen and offers the optional copy check before
advancing one year, starting the next chart in January. Unused cycles
remain unlisted and no calendar grid is shown in the terminal. For a
copy-check mismatch, the observatory identifies each differing cycle
with both the expected day and the entered day so you can correct the
paper chart and reenter it or press Enter to skip; no comparison data is
kept after advancing or ending the session, and the check is not proof
about a later reading. An invalid constellation retries the same epoch
without repeating the reminder or losing earlier charts. Press Enter on
an empty constellation line to stop without consuming that epoch, or
finish at epoch `9999`, which waits for `Press Enter to exit` without
wrapping.

### Read a chart

```bash
parade read
```

Enter `02`, `2026`, the hidden gravitational constant and the marked
phases from January onward, `24,9,9`, without month numbers or leading
zeroes. Press Enter on the empty line to open the results:

```text
Orbital model: 02
Epoch: 2026
Gravitational constant:
Phases for epoch 2026: 24,9,9
Phases for epoch 2027:
```

```text
Observation results

Epoch 2026    "cat"

Press Enter to exit
```

Press Enter again to dismiss the results and restore the previous
screen. With the same constant in epoch `2027`, entering `16,25,4` also
reads `"cat"`. Quotation marks show where the constellation starts and
ends, so leading and trailing voids stay visible.

#### Walkthrough: damaged and missing marks

Run `parade read` (or `python -m parade read`) and enter orbital model
`02`, epoch `2026` and the hidden fictional gravitational constant
`café under stars`. All private entries stay inside the protected
terminal prompts — never pass them on the command line, in an
environment variable or through redirected input.

1. At `Phases for epoch 2026: `, enter `24,?,9`. The `?` holds the
   unreadable February mark so March stays aligned in the third cycle.
2. At `Phases for epoch 2027: `, enter `16,31`. The observatory flags
   February, creates no extra epoch, keeps the 2026 reading and prompts
   again at `2027`.
3. At that same `Phases for epoch 2027: ` prompt, enter `-` on a line
   of its own to reserve the entire missing chart without guessing its
   length.
4. At `Phases for epoch 2028: `, enter `30,20,20`. February 20 is a
   void in the leap year 2028.
5. At `Phases for epoch 2029: `, press Enter on an empty line to end
   input and open **Observation results**.

```text
Orbital model: 02
Epoch: 2026
Gravitational constant:
Phases for epoch 2026: 24,?,9
Phases for epoch 2027: 16,31
Cycle 2 (February) has no such day. Check the date on the ephemeris.
Phases for epoch 2027: -
Phases for epoch 2028: 30,20,20
Phases for epoch 2029:
```

```text
Observation results

Epoch 2026    "c?t"
Epoch 2027    [missing]
Epoch 2028    "a b"

Press Enter to exit
```

A `?` reserves one unreadable cycle inside a chart and stays inside the
quotes. A lone `-` reserves an entire missing chart and appears as
`[missing]` without quotes. A space inside quotes is a void, and an
empty line ends the series without adding an epoch. Retrying an invalid
line keeps all earlier readings and advances only once after an accepted
entry.

If a series has more rows than fit on one screen, scroll inside the
alternate screen with `Up`, `Down`, `j`, `k`, `Page Up`, `Page Down`,
`Space`, `Home` or `End`. Press Enter separately to dismiss
**Observation results** and restore the previous screen without leaving
the readings in normal scrollback.

### Observe one celestial body

```bash
parade observe
```

Enter the orbital model, epoch, cycle, hidden gravitational constant, its
hidden confirmation and the hidden celestial body. For cycle `1` and the
body `c` in 2026 the result is `Epoch 2026    Cycle 1    Phase 24`. The
body itself is never shown.

### Interpret one phase

```bash
parade interpret
```

Enter the orbital model, epoch, cycle, hidden gravitational constant and
the marked phase. Cycle `3`, phase `9` in 2026 gives
`Epoch 2026    Cycle 3    Phase 9    "t"`, even when the January and
February marks are missing.

### Print calendars

Generate printable PDF calendars (requires optional dependency):

```bash
pip install parade-of-planets[print]
```

```bash
parade-print --start 2026 --years 6
# → parade_2026_6y.pdf

parade-print --start 2026 --years 6 --output calendars.pdf
```

Each page contains 2 years in a 4x3 month grid layout, optimized for A4 portrait printing. Pages are numbered `[1/N]`.

## Library API

```python
from parade import chart_constellation, interpret_phase, observe_phase, read_constellation_chart

# Fictional reference observation under orbital model 02.
chart_constellation("cat", 2026, "café under stars")  # [(1, 24), (2, 9), (3, 9)]
chart_constellation("cat", 2027, "café under stars")  # [(1, 16), (2, 25), (3, 4)]
read_constellation_chart([24, 9, 9], 2026, "café under stars")  # "cat"
observe_phase("c", 2026, 1, "café under stars")  # 24
interpret_phase(9, 2026, 3, "café under stars")  # "t"
```

Each call performs the 2 GiB epoch calculation at most once. Invalid
entries and charts containing only unknown phases need no calculation.
The library applies the Unicode rules to every gravitational constant.
The creation checks and confirmation prompts belong to the terminal
commands.

## Gravitational constant

- Every entry is text in any language. Even exactly 64 hexadecimal
  characters are read as ordinary text.
- The entry is normalized to Unicode NFC, so composed and decomposed
  accents agree. Case, punctuation and every space, including leading and
  trailing ones, remain significant.
- A character the observatory's Unicode version does not know stops the
  observation without showing the character or the phrase. Update the
  observatory and keep the orbital model printed on the chart.
- `observe` and `chart` need at least 16 characters after NFC, with no
  required capitals, digits or punctuation, and ask for the constant again
  to confirm it. If the two entries differ, both are asked for again.
- `observe` and `chart` also decline a phrase made only of whitespace, one
  character repeated throughout, a short sequence repeated throughout
  (such as `abcabcabcabcabcabc`) or an exact match on the bundled offline
  list of common weak choices, and ask again without showing the entry.
  Longer phrases that merely contain a listed word or phrase remain
  accepted, spaces in any other phrase stay significant, and a
  constellation may still consist entirely of voids.
- `interpret` and `read` ask once, with no minimum length, repetition
  check, common-phrase check or confirmation, so an existing chart stays
  readable even if its phrase is later added to the list.

## Development Setup

### Prerequisites

- Python 3.12+
- [mise](https://mise.jdx.dev/) task runner

### Getting started

```bash
mise install           # install Python version from mise.toml
mise run install       # install package and dev dependencies
mise run hooks:install # set up pre-commit hooks
```

### Common tasks

All dev tooling is unified under `mise run`:

| Command | Description |
|---|---|
| `mise run check` | Run all checks (lint, format, typecheck, tests) |
| `mise run test` | Run tests with coverage |
| `mise run test:single -- RoundTrip` | Run tests matching a pattern |
| `mise run lint` | Run ruff linter |
| `mise run lint:fix` | Run ruff linter with auto-fix |
| `mise run format` | Run ruff formatter |
| `mise run format:check` | Check formatting without changes |
| `mise run typecheck` | Run mypy strict type checking |
| `mise run hooks` | Run all pre-commit hooks manually |
| `mise run chart` | Start a protected `chart` session (also `observe`, `interpret`, `read`) |
| `mise run print -- --start 2026 --years 6` | Generate printable PDF calendars |

Run `mise tasks` to see the full list.

### CI notes

The release compatibility workflow (`.github/workflows/release-check.yml`)
currently runs its macOS job on `macos-15-intel` rather than `macos-latest`
(`arm64`) to avoid GitHub-hosted macOS `arm64` runner queue timeouts.
GitHub plans to deprecate macOS 15 Intel runners in August 2027 and retire
them in November 2027; switch that matrix entry back to a current Apple
Silicon runner (such as `macos-latest`) before then.
