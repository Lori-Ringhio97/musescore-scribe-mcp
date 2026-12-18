"""Measure a printed page of music: staves, drift, bar lines, noteheads.

This is not an optical music recognition engine and it is not trying to become
one. It measures what can be measured without interpretation and reports it with
the evidence: the five lines of each staff, how far each staff drifts across the
page, where the bar lines fall, and which diatonic steps carry a notehead at
each onset, with the ink coverage that says so. What a note *is* - its duration,
its accidental, its voice, whether that curve is a tie or a slur - stays with
the reader, which on this server is a vision-capable client looking at the same
page.

The division is deliberate. Everything in here is arithmetic a reader cannot do
reliably by eye at a thousand notes a page: counting ledger lines, telling two
touching heads from the note between them, noticing that a staff has drifted
half a step under the ruler. Everything left out is a judgement a reader makes
better than a threshold.

Nothing is imported here. The page-measuring modules (:mod:`.raster`,
:mod:`.reader`, :mod:`.staves` and the rest) need numpy, which is optional;
the ones that do not - :mod:`.engraved`, :mod:`.recognizers`, :mod:`.vote`,
:mod:`.draft_bars` - are imported by the server whether or not numpy is
installed, and importing this package must not pull numpy in with them.
Import each module by its own path.
"""
