# Keep the chart on paper and the gravitational constant with the observer

An observer must be able to read a chart offline at another observatory
with the marked ephemeris and the same gravitational constant. Anyone may
see every phase, know the epoch and have the complete observatory
software. The design must keep the constellation private under those
conditions, assuming a gravitational constant that is hard to guess.

## Consequences

The [one mark per cycle](0003-one-mark-per-month.md) layout reveals the
number of celestial bodies, including voids, to anyone who sees the chart.

The ephemeris carries the epoch, the [orbital model number](0006-printed-orbital-model.md)
and the observed phases. The observer only needs to remember the
gravitational constant. There is no companion file or online account to
maintain. The observatory never prints, logs or saves the gravitational
constant. If the observer forgets it, the observatory cannot recover it.

## Choosing epochs

Use the Gregorian calendar for every epoch from `0001` through `9999`,
including the years before its historical adoption. Observations and
[printed ephemerides](0006-printed-orbital-model.md#year-heading) share
these bounds. A series ends at `9999` and never wraps to `0001`.

The observer uses a different epoch for each new constellation with the
same gravitational constant. Reusing the same epoch would let someone
compare the charts and recognize matching bodies in the same cycles.

The observatory keeps no history of epochs, constellations, phases or
gravitational constants between runs, so it cannot detect reuse across
runs. Show this reminder once at the start of an `observe` or `chart`
session, even for a long series. It requires no reply and never appears
when reading.

```text
Use a different epoch for each new constellation
observed with the same gravitational constant.
```

## Entering the gravitational constant

The observer chooses the gravitational constant. The observatory offers
no generator for it. The terminal hides each entry and always reads it
as text, even when it consists of exactly 64 hexadecimal characters.
This gives the observer one interpretation to remember, regardless of
the length or appearance of the phrase.

The phrase may contain letters from any language, spaces, digits and
special characters. The twelve-body limit applies only to the constellation.
The observatory applies [Unicode NFC](0005-computer-observations.md#reading-the-same-phrase-on-another-computer)
to each complete entry before measuring its length, comparing the two
entries or using the constant for an observation. Case, punctuation and
every space, including leading and trailing spaces, remain significant.

### Choosing a constant for new observations

For `observe` and `chart`, require at least 16 characters after NFC.
Even long phrases can be easy to guess. Reject an entry if any of the
following conditions apply.

- It consists entirely of whitespace.
- It repeats a single character, such as 16 copies of `a` or 64 zeroes.
- It repeats an obvious short sequence throughout, such as `abcabcabcabcabcabc`.
- The entire phrase matches a common weak choice on a small list bundled
  with the observatory. Check it offline without matching individual
  words inside a longer phrase.

Ask for another entry without quoting the rejected one. The observer
can use a phrase without capital letters, digits or punctuation. These
checks apply only to the gravitational constant. A constellation can
still consist entirely of voids.

The observer enters the constant twice before any phases are shown. If
the entries differ, the observatory asks the observer to enter both
again. One matching pair covers the entire series. This catches typing
mistakes while the observer can still correct them, since
[reading a chart](0002-reading-valid-phases.md) cannot confirm the
original constant.

### Reading existing observations

For `interpret` and `read`, the observer enters the gravitational constant
once. Keep the [model's Unicode rules](0005-computer-observations.md#reading-the-same-phrase-on-another-computer)
but skip all checks for length, repetition and common choices. A change
to the bundled list must never prevent an observer from reading an
existing chart.

## Individual charts and series

The observer chooses the epoch for a single chart or the first epoch
for a series. Neither `chart` nor `read` requires a count in advance.
The terminal shows the current epoch before each line. Pressing Enter
on an empty line ends input without consuming another epoch. When
reading, this leaves the [results on screen](0003-one-mark-per-month.md#displaying-a-reading)
until the observer presses Enter again.

When charting, the observer enters one constellation per line. Starting
in 2026, the three lines `cat`, `dog` and `sun` produce charts for 2026,
2027 and 2028 respectively. Every space represents a void, so a line
containing a single space charts one void.

When reading, the observer enters one year's phases per line from
January onward. Enter just the day numbers separated by commas, as in
[`24,9,9`](../orbital-model-02.md#entering-phases). The observatory
supplies the month numbers and any leading zeroes. Each accepted chart
advances the series by one epoch. The observer can also read the 2027
chart on its own.

If a line contains an impossible date or a silent phase, identify the
cycle and prompt again for the same epoch. Keep all earlier results in
the current session. For instance, if February 31 appears on the
fifteenth line, the observer only needs to reenter that year's phases.

### Reading a series with gaps

The observer enters `-` alone on a line for a missing chart. The
observatory reports `[missing]` for that epoch and advances one year.
It leaves the length of the missing constellation unknown. A
[question mark](0003-one-mark-per-month.md#reading-an-incomplete-chart)
reserves just one cycle within a chart.

Using the [reference observations](../orbital-model-02.md#reference-observations),
the observer can read 2026 and 2028 even if the 2027 chart is missing.

| Epoch shown | Example input | Effect |
| --- | --- | --- |
| 2026 | `24,?,9` | Show `"c?t"`, leaving February unknown. |
| 2027 | `16,31` | Flag February 31 and prompt again for 2027. |
| 2027 | `-` | Show `[missing]` for 2027. |
| 2028 | `30,20,20` | Show `"a b"`, including the void in February. |
| 2029 | Empty line | End the series after 2028. |
