# Keep the orbital model number on the ephemeris

The observer may return to a chart decades later with a different
computer. The printed ephemeris must identify the orbital model so
the gravitational constant is the only thing the observer has to
remember. A model number is permanent once released, and future
observatories must retain every model starting with model 02.

## Year heading

Print each [epoch](0001-paper-charts.md#choosing-epochs) as four digits.
The first and last requested years must both fall within `0001` to
`9999`. Check the entire range before producing the ephemeris.

Print the orbital model number in black at the right of each year
heading, using `Orbital model 02` for model 2. Keep the year centered
and the project's planetary arc at the left. The digits identify the
model directly, even on a monochrome copy. The arc is decorative and
the observer never has to count the planets.

Repeat the label for both years on a two-year page. Each half remains
usable on its own. Leave an unused half-page blank. The label occupies
no date and requires no handwritten marks.

## Reading the number

Use the same words in the terminal when asking which model the observer
sees on the ephemeris. Accept `02` and `2` as the same model for charting
and reading, including when a later observatory release is installed.
For example, a 2027 chart headed `Orbital model 02` always uses model 2.
For a series printed with one model, ask for the number only once.

If the number is missing or unsupported, ask the observer to check the
heading. Never guess a model from the epoch, the phases or the current
software release. A different model could yield another plausible
constellation.

## Checking future releases

Keep fixed reference observations for model 02 with the project. Use
only fictional gravitational constants and constellations. Each example
records the model, epoch, gravitational constant, constellation and
expected phases in calendar order.

The [model 02 reference observations](../orbital-model-02.md#reference-observations)
cover a chart read on its own and in a series, a leap year and a full
year with voids at both ends.

Before every release, run the [automated terminal checks](0007-protect-terminal-input.md#automated-terminal-checks)
and verify the [reference entries](0005-computer-observations.md#reference-entries-for-model-02)
and complete observations on Linux, macOS and Windows. Charting must
match every recorded date. Reading those recorded dates must recover
the exact constellation, including its voids. A round trip alone could
miss a change that affected both operations.

Keep the expected observations fixed across releases. A release that
changes even one model 02 date fails the compatibility check. A new
calculation requires a new model number and continued support for 02.
