# Parade of Planets

An observer records a **Constellation** on a calendar as a **Chart** and uses
the **Gravitational constant** to read it back.

## Language

**Constellation**:
An ordered sequence of one to twelve **Celestial bodies**.

**Celestial body**:
One entry in the catalog, represented by a lowercase letter from `a` to `z`
or a **Void**.

**Void**:
A single space in a **Constellation**. Each void occupies one position,
even at the beginning or end of a constellation.

**Gravitational constant**:
The phrase an observer remembers and enters both when charting a
**Constellation** and when reading its **Chart**. It stays with the
observer even when the entire **Ephemeris** is on display.

**Epoch**:
The Gregorian year from `0001` through `9999` that distinguishes a **Chart**
from others made with the same **Gravitational constant**. It can differ
from the year when the observer makes or reads the chart.

**Orbital model**:
The numbered set of rules that relates **Celestial bodies** to **Phases**.
Its number stays with the **Chart** across observatory software updates.

**Cycle**:
A month within an **Epoch**.

**Phase**:
A day within a **Cycle**. Exactly 27 days can represent **Celestial
bodies**, one for each letter and one for the **Void**.

**Silent phase**:
A day in a **Cycle** that represents no **Celestial body**. The **Epoch**
and **Cycle** alone determine which phases are silent.

**Unknown phase**:
A mark the observer can no longer read in a known **Cycle**. A question
mark (`?`) holds its place and leaves the corresponding **Celestial body**
unknown.

**Chart**:
The **Phases** of one **Constellation** in a single **Epoch** under one
**Orbital model**. Each **Celestial body**, including a **Void**, occupies
one successive **Cycle**, starting in January.

**Series**:
A sequence of **Charts** for consecutive **Epochs** that share one
**Gravitational constant**. Each **Chart** can also be read on its own.

**Missing chart**:
An entire **Chart** unavailable to the observer for a known **Epoch**.
The year keeps its place in the **Series**, even when the number of
observations for that year is unknown.

**Ephemeris**:
The calendar on which the observer views or records a **Chart**. A blank
ephemeris includes the **Epoch**, the **Orbital model** number and the
dates before the observer adds any marks.
