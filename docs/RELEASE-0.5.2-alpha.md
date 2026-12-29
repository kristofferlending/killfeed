# KillFeed 0.5.2-alpha

Recordings are now kept until the space is actually needed, instead of being deleted the moment they
have been clipped.

**Download:** `KillFeed.exe` below (about 175 MB — ffmpeg and Tesseract are bundled). Windows 10/11.
SmartScreen warns once because the alpha is not code-signed: *More info → Run anyway*. The SHA-256 of
the exe is at the bottom of these notes.

Walkthrough: **https://killfeed.no/guide**

---

## Changed: recordings are kept until space is needed

*Delete old recordings when space is needed* used to delete every recording as soon as it was
clipped. That freed space, but it also meant nothing could ever be clipped again. When the
long-recording bug fixed in 0.5.1 was found, the night it had ruined had been deleted the morning
before — with its two best moments in it.

Now it is a compromise between time and space, with three numbers under **Advanced → Disk space**.
Each has a slider to feel out the trade-off and a field for your own number — the field also takes
numbers beyond the slider. Next to each one it says what the number means in time, worked out from
how much you have recorded over the last four weeks: *500 GB ≈ 6 days of recording at your recent
pace*.

- **Keep at most** (500 GB by default). When your recordings add up to more than this, the oldest are
  deleted until they fit.
- **Keep every recording for at least** (7 days by default). A recording younger than this is never
  deleted for the GB limit — time to look through a whole session, even after a week away, and for
  KillFeed to clip it again if something turns out to be wrong.
- **Always leave free on the disk** (100 GB by default). The disk always wins: if it gets below this,
  older recordings go even if they are younger than the days above, still oldest first.

The same checks as before apply to every single recording, because a delete cannot be undone: only
recordings that clipped without an error, only ones where kill text was actually read, and never one
a recap still needs. The settings page shows where you stand — *Recordings: 412 GB of 500 GB · you can
re-clip back to 24 Oct (9 days) · 230 GB free* — and tells you if recordings where no kill text was
read are taking up space, since those are never deleted automatically.

## New: OBS starts recording when the game starts

Tick *Start the OBS recording when the game starts* under **Settings → Behaviour**. When WARDOGS
starts, KillFeed starts the OBS recording, and stops it again when you close the game. If OBS is not
running, KillFeed starts it with the recording on. A recording you started yourself is left alone.

It talks to OBS through OBS's own WebSocket server, which is built into OBS 28 and newer. Turn it on
once in OBS under *Tools → WebSocket Server Settings → Enable WebSocket server*. KillFeed uses the
password OBS saved there, so you do not type it anywhere. If the server is off, the log says so the
first time the game starts.

If you record vertical with Aitum Stream Suite, its vertical recording is a separate output that
does not start with the main recording. KillFeed starts and stops it too (the output named
*Vertical Record*, through Aitum's own WebSocket requests), and about 20 seconds later checks that
a new file actually appeared in your vertical folder — the log says either way.

## Fixed: recordings OBS did not get to finish are clipped

If OBS or the PC stops in the middle of a recording, the file plays fine but has no length written
in it. KillFeed gave up on such files with the error `'duration'`, and never tried them again. It now
reads the length from the end of the file. A recording that failed in an older version of KillFeed
gets one new try when you update, so a session lost that way is clipped now.

## Fixed: old clips in the queue are no longer retired while the queue is empty

The nightly upload retires a clip that has waited more than 21 days. That is meant to keep the queue
fresh when there is plenty to choose from, but it also retired good clips on nights when nothing
else was waiting — and the cleanup then deleted them in the same run, because it counted from when
the file was made, not from when the clip was retired. Now old clips are only retired when there are
enough new ones to fill the night's slots. A clip you have marked *worth posting* never expires, and
the cleanup waits 7 days from the day a clip was uploaded or retired.

## Changed: the clip browser answers at once and stays put

- Pressing **+**, **−**, *Numbers are right* or a rating changes the card the moment you press. Saving
  happens in the background; if it fails, the card goes back and says why.
- The list no longer re-sorts under your finger. A card you have touched stays where it is, also if
  it moves to Other, until you change view or search, or press **Sort again**, which appears when
  the order no longer matches the numbers.
- An empty view says what is empty and has a button out: *Clear the search* or *Show all clips*.
- The buttons say what they do: *▲ Post*, *▼ Never*, *Numbers are right*, *Reset*.
- Buttons are bigger, and 44 px on a touch screen; on a phone the cards are one per row.

## Changed: a clip's length no longer lowers its score

The score that orders the clip browser and the upload queue used to take half a point off for every
second over 22. Measured against 114 shorts on our own channel, longer clips got slightly *more* views,
not fewer — viewers watch 14–21 seconds either way. Worse, the penalty pushed most 30–40 second clips
below zero. The nightly upload took that as "nothing qualifies" and only let one clip through a night. The score
is now simply one point a kill, two a vehicle and one per 100 m.

## Fixed: "Cannot clip yet" from a file that was only busy

Before each round KillFeed checks that it can write to the output folder by creating a small test
file and deleting it again. Windows Defender or the search indexer sometimes opens a brand-new file
for a moment, and then the delete failed with *"being used by another process"* — and KillFeed told
you to pick another folder, even though the folder was fine and the next round worked. Now it waits
a moment and tries again, and a test file that cannot be deleted right away is simply cleaned up the
next time. Only a folder it really cannot write to is reported.

---

Feedback: press *Send feedback* in the app. It puts a zip on your desktop with the log, your settings,
the clip list and the text KillFeed read — never video. It contains file paths with your Windows user
name and the names of players in your recordings, so look at it before you post it publicly; you can
also send it to us privately on [Discord](https://discord.gg/YSRt9t7gq).
