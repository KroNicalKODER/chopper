# RPA Challenge

28 December 2026

The [RPA Challenge](https://www.rpachallenge.com/) is a public test for automation tools. You type 10 people from an Excel file into a form with
7 fields, and the fields change places after every submit. The site checks the 70 values and measures the time itself. We did not make it and cannot change it.

## Result

| Run | Right, says the site | Time, says the site | AI calls |
|---|---|---|---|
| [1](rpa-challenge-run1.png) | 70 of 70 | 33.0 s | 0 |
| [2](rpa-challenge-run2.png) | 70 of 70 | 45.0 s | 0 |
| [3](rpa-challenge-run3.png) | 70 of 70 | 37.9 s | 0 |
| [4](rpa-challenge-run4.png) | 70 of 70 | 30.9 s | 0 |

![The site's own result after run 4](rpa-challenge-run4.png)

## How it ran

1. Chopper downloaded the site's Excel file.
2. It recorded one practice round with an invented person, which took about 7 s. The site allows practice before Start.
3. It pressed Start and replayed that recording once for each of the 10 people. The replays use no AI.

## Read this with the numbers

- **The recording was made by a script** that calls Chopper's tools, not by an AI working the page out.
- **The script also approved every Submit at once.** Normally Chopper waits there for your click, and that time would be added.
- **Other programs kept the PC busy** during all four runs, so the times vary.
- **Speed is not the point here.** Scripts written for this one page [report](https://github.com/Dalendarth/rpa-challenge-playwright) 1.5 s. Chopper works in a
  visible browser window and checks every value after typing it.
- One more start ended before the challenge began, because our script did not wait for the slow Excel download. The script now waits.

## What we had to fix first

The page does not tell programs which label belongs to which box. Before this test Chopper could not find these boxes by name, and a recording with several
nameless boxes would have used the first one. Now it uses the words in front of a box, and a replay stops if it is still unclear which box is meant.

## With an AI making the recording

Later the same day a real AI, working through Chopper's app, got one sentence: fill in and submit one practice round, and save it as a Chop. It found the 7 boxes,
filled them in and asked before Submit, about 50 s in all. Replaying that Chop without AI, the site said 70 of 70 twice, in 33.8 s and 31.5 s. A script approved the Submits here too.

Then the page was switched to Romanian, so most labels had new names. The Chop stopped at the first box, the AI repaired it, and the repaired version filled in the Romanian form
3 of 3 times without AI, in a new process. The first repair did not survive a restart, because Chopper had hidden the label "Numele de Familie" as if it were a person's name. That is fixed.

## Run it yourself

After [setting Chopper up from the source](../../README.md#set-it-up-from-the-source), with Google Chrome installed:

```powershell
cd chopper
.\.venv\Scripts\python.exe probes\bench_rpa_challenge.py --runs 3
```

The script is [bench_rpa_challenge.py](../../chopper/probes/bench_rpa_challenge.py). It prints what the site says and saves a picture of each result.
