# Keep observations private at the terminal

The [alternate screen](0003-one-mark-per-month.md#require-the-alternate-screen)
reduces the chance of leaving observations in terminal scrollback.
A terminal can still display what the observer types. Before collecting
observation data, `observe`, `interpret`, `chart` and `read` must confirm
the alternate screen and hidden input independently.

## Require hidden input

Read the gravitational constant, its confirmation, individual bodies
and constellations only through hidden interactive terminal input.
Never accept them through command arguments, environment variables,
files or redirected standard input. If hidden input cannot be confirmed
or stops working, treat this as a fatal error and stop immediately.
Never fall back to visible input or offer a way to continue.

```text
Hidden input required. Run this command in a terminal that can hide input.
```

Only display a requested reading on the active alternate screen.
Keep the gravitational constant and the observer's text out of logs,
JSON and diagnostics. Even when rejecting an old option such as
`--constant` or `--constellation`, never echo its value or reproduce
the command line.

## Handle errors without exposing entries

Before the [memory-intensive calculation](0005-computer-observations.md#use-the-epoch-and-the-orbital-model-number),
check the model, epoch, cycle, applicable phrase rules and the complete
input line. Check the catalog and length when charting. When reading,
check the number of positions, separators, calendar dates and
[silent phases](0002-reading-valid-phases.md). These checks need no
epoch result. A question mark occupies one position. An empty line or a
[missing chart](0001-paper-charts.md#reading-a-series-with-gaps) needs
no calculation.

For a correctable entry, identify the affected field or cycle without
quoting the input. Prompt again at the same epoch and keep earlier
results in the session. For instance, `24,,9` needs a February entry
or `?`. A thirteenth position exceeds the limit of twelve.

For a fatal error, restore the previous screen and terminal input
settings whenever possible, write a short diagnostic to standard error
and exit with a nonzero status. Never expose a traceback or raw exception
text to the observer. Restore the terminal on normal exit and cancellation
as well.

## Automated terminal checks

Exercise the command-line interface with fictional entries on Linux,
macOS and Windows. Inspect terminal output, standard output, standard
error, JSON and logs for unintended copies of those entries.

| Scenario | Required outcome |
| --- | --- |
| Either protection is unavailable while the other works | Each observation command stops before input. Help and blank printing still work. |
| Either protection is lost during a session | Stop without repeating entries or readings on the normal screen. |
| Old options, redirected input, a file or an environment variable supply a phrase | No supplied value is used or echoed. |
| Each [weak phrase case](0001-paper-charts.md#choosing-a-constant-for-new-observations) is tried | Prompt again without displaying it for new observations. The same phrase remains usable for reading. |
| An existing phrase is added to the bundled list | A previously recorded chart still gives the same reading. |
| Several epochs are charted and then read | Show the [epoch reminder](0001-paper-charts.md#choosing-epochs) once while charting and never while reading. |
| An invalid entry follows a valid epoch | Skip the memory-intensive calculation for the rejected entry. Preserve the earlier result and retry the same epoch. |
| An observation succeeds, is cancelled or fails unexpectedly | Restore the terminal whenever possible. Only the requested reading may reveal a body or constellation on screen. No traceback or private data in diagnostics. |
