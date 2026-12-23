# Orbital model 02

Orbital model 02 fixes the rules for matching each celestial body to
one of [27 available phases](adr/0002-reading-valid-phases.md) in a
cycle. The rules apply to [epochs 0001 through 9999](adr/0001-paper-charts.md#choosing-epochs).
The input format, ordering rules and [reference observations](#reference-observations)
must stay the same in [every release](adr/0006-printed-orbital-model.md#checking-future-releases).

## Entering phases

The observer enters the day numbers separated by commas, starting in
January. No leading zeroes or month numbers are required. For epoch
2026, the entry `24,9,9` means January 24, February 9 and March 9.
The observatory supplies the month from each position and adds leading
zeroes when preparing the calculation.

| Position in the entry | Date on the ephemeris | Text used in the calculation |
| --- | --- | --- |
| First | January 24 | `parade/02/phase/2026/01/24` |
| Second | February 9 | `parade/02/phase/2026/02/09` |
| Third | March 9 | `parade/02/phase/2026/03/09` |

An [unknown phase](adr/0003-one-mark-per-month.md#reading-an-incomplete-chart)
still occupies its position. In `24,?,9`, the last day belongs to March.

## Calculation inputs

Use the literal ASCII text below, including the slashes and lowercase
letters. Replace each field with decimal digits, adding zeroes on the
left to fill its width. Add no spaces, line endings or terminators.
Both `2` and `02` select the literal model number `02`.

| Purpose | Pattern | Example |
| --- | --- | --- |
| Starting value for the epoch | `parade/02/y/YYYY` | `parade/02/y/2026` |
| Value for a calendar day | `parade/02/phase/YYYY/MM/DD` | `parade/02/phase/2026/01/01` |
| Orbital signature for a body | `parade/02/body/YYYY/MM/BB` | `parade/02/body/2026/01/00` |

`YYYY` is the epoch. `MM` runs from `01` to `12`. `DD` runs from `01`
through the last real day of the cycle. Catalog numbers `BB` run from
`00` for `a` to `25` for `z`, followed by `26` for the void.

## Matching bodies to phases

1. Once per epoch, use the [first recommended profile in RFC 9106, section 4](https://www.rfc-editor.org/rfc/rfc9106.html#section-4).
   Input `P` is the [gravitational constant in NFC and UTF-8](adr/0005-computer-observations.md#reading-the-same-phrase-on-another-computer).
   Input `S` is the 16-byte [starting value shared by all observers for the epoch](adr/0005-computer-observations.md#use-the-epoch-and-the-orbital-model-number).
   Use version `0x13`, type `2`, 2,097,152 KiB total, one pass, four
   lanes and a 32-byte result. Leave inputs `K` and `X` empty.
2. For every day in the cycle, calculate its phase value using
   [FIPS 180-4, section 6.2](https://csrc.nist.gov/files/pubs/fips/180-4/final/docs/fips180-4.pdf)
   over the calendar day text. Take the 27 smallest results, breaking
   ties by earlier day. Sort just those 27 days into calendar order.
3. For each catalog number, calculate its
   [256-bit orbital signature](https://www.rfc-editor.org/rfc/rfc4231.html#section-4.2)
   using the raw 32-byte epoch result for `Key` and the body text for
   `Data`. Order the bodies by increasing signature, breaking ties by
   lower catalog number.
4. Pair the ordered bodies with the ordered days by position. Look up
   either member of a pair to get the other.

For both rankings, compare all 32 bytes from left to right as unsigned
values. The first unequal byte determines the order.

## Reference observations

The fictional gravitational constant is `café under stars`. The two
[equivalent spellings](adr/0005-computer-observations.md#reference-entries-for-model-02)
give the same results. Quotes delimit each constellation. The first
phase belongs to January.

| Epoch | Constellation | Phases | Check |
| --- | --- | --- | --- |
| 2026 | `"cat"` | `24,9,9` | Each individual observation agrees with the chart. |
| 2027 | `"cat"` | `16,25,4` | Reading this chart alone agrees with reading it second in a series. |
| 2028 | `"a b"` | `30,20,20` | February 20 represents a void in a leap year. |
| 2029 | `" abcdefghij "` | `4,24,18,27,8,7,24,31,12,16,10,21` | January and December both represent voids. |

### January 2026

Days `5,12,21,22` are silent for every observer. With the example
constant, the first available day represents a void, the twentieth
available day is January 24 and represents `c`, and the last represents
`u`. Reading `24,?,9` preserves February's position and yields `"c?t"`.

### Calendar checks

| Cycle | Silent phases |
| --- | --- |
| January 0001 | `12,20,21,29` |
| February 1900 | `25` |
| February 2000 | `7,28` |
| February 2028 | `12,13` |
| December 9999 | `6,19,23,24` |

## Reproducing the reference observations

From the repository root, run `node tests/reference_model02.mjs` with
Node.js 24.7 or later and 2 GiB of free working memory. This optional
[independent calculation](../tests/reference_model02.mjs) uses
[Node's built-in functions](https://nodejs.org/api/crypto.html#cryptoargon2syncalgorithm-parameters)
and only the fictional entries above. It checks charting and reading
separately against the recorded examples. It also checks the silent
phases, January 2026 positions and incomplete chart. A mismatch causes
the command to exit with an error.

Run `python -m tests.release_gate` separately to check the Python
observatory against the same examples. Keep the published observations
fixed if either check fails.
