# Keep the same calculation settings on every computer

The observatory supports Linux, macOS and Windows on desktops and
laptops. A chart made on any of these systems must yield the same
constellation on the others under the same orbital model and
gravitational constant.

To make each guess at a gravitational constant costly, v2 uses the
[first recommended profile](https://www.rfc-editor.org/rfc/rfc9106.html#section-4)
with 2 GiB of working memory in total, one pass and four lanes.
The observer accepts this memory requirement in exchange for the
extra cost of trying many constants.

## Consequences

These settings are part of the v2 chart format. If the observatory
cannot allocate the required memory, it must report that problem and
stop the calculation. Switching to a smaller profile could silently
produce a different constellation from the same
[paper chart](0001-paper-charts.md).

## Reading the same phrase on another computer

Orbital model 02 applies the same rules to every entry of the
[gravitational constant](0001-paper-charts.md#entering-the-gravitational-constant),
including confirmation, charting and reading.

1. Check the entire entry for code points that the observatory's Unicode
   version classifies as unassigned (`General_Category=Cn`). If any occur,
   stop before calculation, as required for [stabilized strings](https://www.unicode.org/reports/tr15/#Stabilized_Strings).
   Never display the character or the phrase. Ask the observer to
   update the software and keep the orbital model printed on the chart.
2. Normalize the complete phrase to Unicode NFC. Only for
   [new observations](0001-paper-charts.md#choosing-a-constant-for-new-observations),
   apply the length, repetition, local list and confirmation checks
   to that text.
3. Use exactly the [UTF-8](https://www.rfc-editor.org/rfc/rfc3629#section-3)
   bytes of the normalized phrase in the calculation. Add no byte order
   mark or line ending. Never discard or replace characters to make an
   entry fit.

The [Unicode stability policy](https://www.unicode.org/reports/tr15/#Versioning_and_Stability)
guarantees the same NFC result across Unicode versions from 4.1 onward
when both versions recognize every character in the input. This lets
the observer change computers without recording any keyboard or system
settings on the ephemeris.

### Reference entries for model 02

These fictional examples specify the input to the calculation. The
quotes mark the limits of each entry. They are outside the phrase.

| Entry | Expected result |
| --- | --- |
| `"café under stars"` with `U+00E9` | 16 characters, 17 bytes as shown below. |
| The same entry with `U+0065 U+0301` in place of `U+00E9` | Identical bytes. Either entry confirms the other. |
| `"cafe under stars"` | Replace `C3 A9` with `65`. The two entries do not match. |
| `" café under stars "` | Add one `20` byte at each end. |
| The first entry followed by an unassigned code point | Stop without calculating phases or displaying the entry. |

```text
63 61 66 C3 A9 20 75 6E 64 65 72 20 73 74 61 72 73
```

## Use the epoch and the orbital model number

The observatory derives the same starting value for charting and reading
from exactly two inputs, the epoch and the
[orbital model number](0006-printed-orbital-model.md) printed on the
ephemeris. The observer supplies the gravitational constant separately.

Orbital model 02 performs the memory-intensive calculation once per
epoch. For each cycle it uses the result to order the catalog by
[256-bit orbital signatures](https://www.rfc-editor.org/rfc/rfc4231.html#section-4.2).
This ordering assigns the bodies to the
[27 available phases](0002-reading-valid-phases.md) and replaces the
separate random generator used in v1.

Each chart in a series uses its own epoch. For example, the 2027 chart
in a series starting in 2026 uses the same starting value as a standalone
2027 chart. The observer can read that chart without the other years or
any extra marks on paper.

The trade-off is that all observers using the same epoch and orbital
model share this starting value. Someone trying a particular gravitational
constant can reuse that calculation across all such charts.
