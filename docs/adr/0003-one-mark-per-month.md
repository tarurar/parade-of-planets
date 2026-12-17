# Give each celestial body its own cycle

The observer wants to read any celestial body independently using the
gravitational constant, epoch, cycle and phase. Assign one cycle to each
body in order, starting in January, and leave the remaining cycles blank.
This keeps a short chart quick to copy and makes its length visible.

## Examples

| Constellation | January | February | March | April | Remaining cycles |
| --- | --- | --- | --- | --- | --- |
| `cat` | `c` | `a` | `t` | blank | blank |
| `a b` | `a` | void | `b` | blank | blank |

The observer circles one day for each occupied cycle, including February
in `a b`. In `cat`, changing only the March phase to another assigned
phase changes only the third body. January and February still read `ca`.

## Observing one body or a whole constellation

The terminal retains all four observation commands. For the same orbital
model, gravitational constant, epoch and cycle, each individual observation
must agree with the corresponding entry in the complete chart.

| Command | Observation |
| --- | --- |
| `observe` | Find the phase of a single body in a chosen cycle. |
| `interpret` | Read the body at a given phase in a chosen cycle. |
| `chart` | Chart one constellation or a series. |
| `read` | Read one chart or a series. |

For example, the observer can use `interpret` to read March alone even
when the January and February marks are missing.

## Require the alternate screen

Before asking for any observation data, `observe`, `interpret`, `chart`
and `read` must enter the terminal's alternate screen and confirm that
it is active. If the observatory cannot confirm this, it must stop with
a nonzero exit status and a short message such as

```text
Alternate screen required. Run this command in a terminal that supports it.
```

There is no prompt or option to continue on the normal screen. If the
alternate screen becomes unavailable during an observation, stop without
repeating any input or results on the normal screen. Restore the previous
screen on completion, cancellation or error whenever possible.

This reduces the risk of leaving observations in terminal scrollback.
Sending a request to switch screens alone is insufficient. For example,
[xterm can disable the switch](https://invisible-island.net/xterm/ctlseqs/ctlseqs.html#h2-The-Alternate-Screen-Buffer).
Screen recordings can still capture visible observations.

The observatory must also [confirm hidden input independently](0007-protect-terminal-input.md).
Both checks apply on Linux, macOS and Windows. Help (`--help`) and
printing blank ephemerides (`parade-print`) can run without either
check. Neither operation asks for a gravitational constant or displays
an observation.

## Copying a chart

The terminal shows the epoch and orbital model followed by a list of
months and days in calendar order. Each occupied cycle gets one line.
The calendar grid belongs only on the blank printed ephemeris. The
terminal hides the constellation and gravitational constant during entry
and keeps both out of command arguments and JSON output.

The observer can skip the copy check or enter the dates from the paper
during the same session. The observatory compares them with the list for
that epoch. For example, if the list shows March 22 and the observer
enters March 23, the terminal identifies March and shows both days.
The observatory keeps no copy for a later session.

## Displaying a reading

An empty line ends input for `read` and opens the complete list of
results in epoch order. The observer can scroll through the list within
the alternate screen, even when it spans several screens. Wait for a
separate press of Enter before closing the results and restoring the
previous screen.

Show the epoch and enclose each recovered constellation in double
quotes so the observer can see leading and trailing voids. Keep each
unknown phase inside the quotes. A missing chart has no constellation,
so its marker stands alone.

```text
Observation results

Epoch 2026    "cat"
Epoch 2027    "dog"
Epoch 2028    [missing]
Epoch 2029    "pl?net"
Epoch 2030    " sun "

Press Enter to exit
```

## Reading an incomplete chart

The observer enters `?` for each unreadable mark. In the
[2026 reference observation](../orbital-model-02.md#reference-observations),
`24,9,9` reads as `cat` and `24,?,9` reads as `c?t`. March stays in
the third position. The same rule applies within each year of a series.

Only a reading can contain `?`. A void has its own marked day, and
unused months after the last body take no input. The observatory never
guesses an unknown body or shifts later observations to fill the gap.
It flags impossible dates and silent phases, and reads any
[different valid phase](0002-reading-valid-phases.md) as entered.
