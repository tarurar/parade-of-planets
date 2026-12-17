# Treat a different valid phase as a different observation

The observer wants to keep the [constellation private](0001-paper-charts.md)
even when the entire ephemeris is visible. A different valid phase may
yield a different constellation, and the observer accepts that outcome.
Requiring proof that a chart has never changed would add marks and prevent
this reading.

## Keep the same 27 days available to every observer

For each cycle, orbital model 02 builds two ordered lists.

1. Assign each real day in the [Gregorian calendar](0001-paper-charts.md#choosing-epochs)
   a [phase value](../orbital-model-02.md#matching-bodies-to-phases)
   using its year, month and day. Keep the 27 days with the smallest
   values and put those days in calendar order. The remaining days are
   silent phases. This step is the same for every observer.
2. Order the 26 letters and the void by their
   [orbital signatures](0005-computer-observations.md#use-the-epoch-and-the-orbital-model-number)
   for that cycle, using the observer's gravitational constant.

Pair the first body with the earliest available day, the second with
the next available day and so on. Charting looks up a body's day.
Reading looks up the body at that day in the same list.

The silent phases vary by epoch and cycle. Days near the end of the month
can appear on a chart, including February 29 in a leap year.

In v1, a phase could become silent when the observer tried a different
gravitational constant. That let someone rule out a proposed constant
from the dates alone. In v2, every accepted constant yields one body per
mark on a valid chart, even when the result contains only voids. The
observatory gives no verdict on which constant was originally used.

## Consequences

March has four silent phases. If March 14 and March 17 are both available
in a given epoch, both remain available under every gravitational constant.
Changing the March mark from one to the other changes only the March body.
March 32 and any silent phase are rejected regardless of the constant.

A different epoch can change both the available days and the bodies they
represent. Someone who knows what to expect in a constellation may still
recognize a plausible reading.

The v2 observatory has no obligation to read v1 charts.
