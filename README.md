# ComedyLocal

Your own comedy TV channel at home. Put your shows in one or more folders, start one command, and every
IPTV player on the local network gets a live channel with a programme guide and a logo.

It is a **live channel, not video on demand**: everybody sees the same thing at the same moment.
It runs entirely on your computer. After installation it needs no internet and no cloud service.

- Shows take turns, four consecutive episodes at a time, and each show remembers where it was.
- FFmpeg runs only while somebody is watching. An idle server uses practically no processor time.
- All viewers share one encoder, whether they use MPEG-TS or HLS.
- Two audio tracks and two subtitle tracks (Romanian and English by default). Every viewer
  chooses their own in the player, without affecting anybody else. Subtitles are off at first.
- The programme is on the TV too: inside the channel, as in digital television, and on a second
  channel that shows the next six hours on the screen, for any player.
- A short clip of the channel is played after every episode.
- Hardware encoding (NVENC, Quick Sync, VAAPI, AMF, Raspberry Pi 4) when it really works, otherwise x264.
- Sent in Full HD (1920x1080, 25 pictures per second), never more. Larger files, such as 4K, are reduced.
- Shows, their order, the logo and the "Up next" announcement can be changed from the web page while
  the channel is on air.
- It looks after itself: new files are noticed within minutes, and a computer that is too slow gets
  a smaller picture instead of a stuttering one.
- One Python program, for Linux, Raspberry Pi 4 and 5, and Windows. It runs as a service:
  with systemd on Linux, and on Windows 11 with an app and an icon beside the clock to look after it.

> [!WARNING]
> **For the local network only.** There is no password. Do not open or forward port 8383 in your
> router. To watch from elsewhere, connect to your home with a VPN such as WireGuard.

## Contents

[Requirements](#requirements) · [Folder layout](#folder-layout) · [Raspberry Pi](#raspberry-pi-4-and-5) · [Linux](#install-on-linux) · [Service](#run-it-as-a-service) · [App](#the-app-a-window-and-an-icon-in-the-panel) · [Windows](#install-on-windows) ·
[Players](#add-the-channel-to-a-player) · [Languages](#change-the-audio-or-subtitle-language) ·
[Logo](#replace-the-logo) · [Clip between episodes](#the-clip-between-episodes) · [Settings](#settings) · [Firewall](#firewall) ·
[Problems](#common-problems) · [How it works](#how-it-works) · [Choices](#choices-made) ·
[Tests](#tests) · [Alternatives](#alternatives)

## Requirements

Viewers share one encoder, so the number of viewers hardly matters for the server. Each one needs
about 6 Mbit/s of network.

- **System:** Windows 10/11 or a Linux with Python 3.11+ (Ubuntu 24.04, Debian 12 or newer), 64-bit,
  and FFmpeg 6.1 or newer (tested with 8.0).
- **Processor:** 4 cores. On an old Core i7-4790K, sending a Full HD file kept 1.3 to 2 of
  8 threads busy without hardware encoding and 0.5 to 0.9 with it; a 4K file about 3.5 and 2.8.
- **Memory:** 4 GB; 8 GB if you have 4K files.
- **Players:** anything that plays 1080p H.264, including Android and Android TV. Android cannot be
  the server.

### Raspberry Pi 4 and 5

`start.sh` recognises both (also the 400, the 500 and the Compute Modules), and the server chooses the settings
that suit them. This is meant for a home with up to five viewers, but it was **not tested on real ones yet**.

| | Raspberry Pi 4 | Raspberry Pi 5 |
| --- | --- | --- |
| Encoding (H.264) | By the board's encoder; if that fails, x264 with the `ultrafast` preset | By the processor, x264 with the `superfast` preset: this board has no H.264 encoder |
| Decoding H.265 files | By the board, if the test at startup succeeds | The same |
| Decoding other files | By the processor | By the processor |

- **System:** the 64-bit Raspberry Pi OS. Version 12 (Bookworm) is the oldest that works; 13 (Trixie) is better, because
  its FFmpeg is newer than 6.1 and episodes change faster. Use Raspberry Pi OS's own `ffmpeg` package: only that one
  can use the board's H.265 decoder.
- **Hardware:** 4 GB of memory, a good power supply, and a network cable: five viewers need about 30 Mbit/s.
- **What it found** is in the log at startup, for example `Raspberry Pi 4 Model B Rev 1.5: using settings that suit it`,
  `Hardware decoder for H.265: …` and `Video encoder: h264_v4l2m2m`. If a Raspberry Pi 4 says `libx264`, add your user
  to the `video` group and restart. `./start.sh --check` shows the same without starting.
- Hardware decoding is used only if a sample comes out exactly as from the processor. If it fails later, the processor takes over.
- Prefer files up to Full HD. If the board cannot keep up, the picture is made smaller by itself. To choose the size
  yourself, set 1280x720 under `[video]`; your own `encoder` and `x264_preset` always win over the automatic ones.

## Folder layout

Each direct subfolder is one show:

```text
Series/
├── My Show/
│   ├── Season 1/
│   │   ├── My Show S01E01 Pilot.mkv
│   │   ├── My Show S01E01 Pilot.ro.srt
│   │   └── My Show S01E02 Second Day.mkv
│   └── Season 2/…
└── Another Show/
    ├── 1x01.mp4
    └── 1x02.mp4
```

Seasons that lie side by side, each in a folder such as `Example.Show.S01.1080p.WEB-GRP` and
`Example.Show.S02.1080p.WEB-GRP`, are recognised as one show, *Example Show*.

- Video: `mkv`, `mp4`, `avi`, `mov`, `m4v`, `ts`, `webm`.
- Order: `S01E01`, `1x01`, `Season 1/Episode 01`; otherwise natural order (2 before 10).
- Samples, trailers and extras are ignored. Season 00 is left out unless you turn it on.
- Subtitles next to the video: `.srt` or `.ass` with the same name, optionally with the language:
  `.ro` `.ron` `.rum` `.en` `.eng`. UTF-8, Windows-1250 and ISO-8859-2 are recognised.
- Subtitles inside the video also work, both text and pictures (Blu-ray, DVD).

**More than one folder or disk?** List them all in `config.toml`:

```toml
[library]
media_dirs = [
    '/media/disk1/Series',
    '/media/disk2/Comedy',
]
```

All of them feed the same channel. The seasons of a show can be spread over several folders, as long as
the show's own folder has the same name everywhere. If a file with the same path is in two of them, the
first one counts. You can also list the folder of a single show (`'/media/disk1/Series/Example Show'`): it is
recognised by its seasons or episodes. A listed folder must not be inside another one. Restart the server after changing the
list; the guide is then planned again, and the shows of an added folder take their turn in the order of shows.

Your files are only ever read, never changed.

## Install on Linux

You need Python 3.11+ and FFmpeg. On Debian and Ubuntu:

```bash
sudo apt install ffmpeg python3-venv git
```

```bash
git clone https://github.com/emil01001101/ComedyLocal.git && cd ComedyLocal
```

```bash
./start.sh --media "/media/series"
```

Repeat `--media` for more folders: `--media "/media/disk1" --media "/media/disk2"`.

The first start prepares a private Python environment, creates `config.toml` with your folders,
reads the library and prints the address to use. Afterwards `./start.sh` is enough. If you
prefer to manage Python yourself:

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt && python -m comedylocal
```

### On a Raspberry Pi

If `git` is missing, install it first: `sudo apt install git`. The first `./start.sh` installs FFmpeg and Python's
`venv` with `apt` if they are missing (it asks for your password), then the Python packages for ARM.

```bash
git clone https://github.com/emil01001101/ComedyLocal.git && cd ComedyLocal
```

```bash
./start.sh install-service --media "/media/series"
```

### Run it as a service

On a Linux with systemd, run this once, without `sudo`; it asks for your password itself:

```bash
./start.sh install-service
```

If there is no `config.toml` yet, add `--media "/media/series"`. From then on ComedyLocal runs in the background, without a terminal, starts with the
computer, and is started again within seconds if it ever crashes. It runs as your user, not as the administrator,
and can write only to its `data` folder.

| Command | What it does |
| --- | --- |
| `./start.sh status` | Shows whether it runs |
| `./start.sh logs` | Shows its messages and follows them; Ctrl+C leaves |
| `./start.sh restart` | After a change in `config.toml` |
| `./start.sh stop`, `./start.sh start` | Until the next reboot; it starts with the computer again |
| `./start.sh uninstall-service` | Removes the service. Settings, data and shows stay |

The usual commands work too: `systemctl status comedylocal`, `journalctl -u comedylocal`.

Installing again is safe: there is only ever one service, `/etc/systemd/system/comedylocal.service`, which is
written again and restarted. Do that after an update or if you move the folder. A manual start, `./start.sh`, still works as before;
stop the service first. Only wrong settings or a missing FFmpeg keep the service from being started again: `./start.sh logs` says what to correct.

**Hardware encoding:** the user that runs ComedyLocal must be allowed to use the graphics card,
usually by being in the `video` and `render` groups.

### The app: a window and an icon in the panel

On a Linux with a desktop, the same app as on Windows looks after the service. Run this once, without `sudo`:

```bash
./start.sh app
```

It downloads what windows need (about 100 MB, only the first time), adds *ComedyLocal* to your menu, and opens it.
Choose your folders and press *Save and start*: the app sets up the service itself, and the system asks for your
password. After signing in, the icon is in the panel, with start, stop, restart and every page of the settings.
GNOME shows such icons only with the *AppIndicator* extension, which Ubuntu has; without a place for the icon, open
the window from the menu.

The app changes `config.toml` in the folder of the project and keeps your comments. To remove it from the desktop,
without touching the channel: `./start.sh uninstall-app`.

**What is the same, and what is not:**

| | Linux with a desktop | Linux without one (a server) | Windows |
| --- | --- | --- | --- |
| The channel, the guide, prime time, timing of shows, hours without programme, web page | yes | yes | yes |
| A service that starts with the computer | systemd | systemd | Windows service |
| Window and icon for the settings | `./start.sh app` | no: web page and `config.toml` | installed |
| Firewall | [one command](#firewall) | [one command](#firewall) | done by the installation |
| Network folders | connected by the system | connected by the system | also in the app, with a password |
| Keeps the computer awake | no: switch off automatic suspend in the power settings | not needed | yes |

## Install on Windows

Windows 11 or 10, 64-bit. Run **`ComedyLocal-Setup-1.2.0.exe`**. Python and FFmpeg are inside, and
nothing else is downloaded. Then choose the folders with your shows in the window that opens, and press
*Save and start*.

The program is not signed, which costs money every year, so Windows warns: *Windows protected your PC* →
*More info* → *Run anyway*. If *Smart App Control* is on, Windows 11 does not allow that; use
[the way without installation](#without-installation) then.

| Part | What it does |
| --- | --- |
| The service *ComedyLocal* | Runs the channel, from the moment the computer starts, without anybody signed in. If it fails, Windows starts it again. It has an account of its own with few rights: it reads your shows and writes only to its `data` folder. |
| The app *ComedyLocal* | Shows what is on air, who is watching and the log, and changes the settings. Mistakes are shown beside the setting and are never saved. |
| The icon beside the clock | The state of the channel at a glance, with start, stop, restart and every page of the settings in its menu. Windows may hide it behind the arrow **^**: drag it out. Closing the app or the icon does not stop the channel. |

- **Settings** are in `C:\ProgramData\ComedyLocal\config.toml`; the app changes only what you changed and keeps
  the comments. Windows asks for permission when you save. The file before is kept as `config.toml.bak`.
- **Network folders** work, for example on a NAS: add `\\server\share\Series` and enter the name and the password
  that you use there. Windows encrypts the password, only for this computer. Letters such as `Z:` are translated.
- **Firewall:** the installation allows the port from your own network only. If Windows calls your home network
  *Public*, the app tells you what to do.
- **Sleep:** the computer stays awake while the channel runs. The *Server* page can limit that to when
  somebody is watching.
- **Update:** run the newer installation program. Settings and progress stay.
- **Remove:** *Settings* → *Apps* → *Installed apps* → *ComedyLocal*. It asks whether to delete your settings too.

The installation program is not offered for download here. It is made on Linux by
[packaging/windows/build.py](packaging/windows/build.py), from official downloads with fixed checksums.

### Without installation

In PowerShell:

```powershell
winget install Python.Python.3.13
winget install Gyan.FFmpeg
```

Open a **new** window, download this project (green *Code* button → *Download ZIP*) and unpack it
to a folder such as `C:\ComedyLocal`. Then:

```powershell
cd C:\ComedyLocal
.\start.bat --media "D:\Series"
```

Afterwards a double click on `start.bat` is enough. In `config.toml`, write Windows paths in
**single** quotes: `media_dirs = ['D:\Series', 'E:\Comedy']`. If FFmpeg is not in PATH, set the full paths of
`ffmpeg.exe` and `ffprobe.exe` under `[ffmpeg]`.

Do not use this together with the installed service: both would want the same port.

**Start with the computer:** open PowerShell with *Run as administrator* and run this once:

```powershell
C:\ComedyLocal\start.bat --autostart
```

It creates a task named `ComedyLocal` in *Task Scheduler*, which runs without a window and without
anybody logged on. To undo: `schtasks /Delete /TN ComedyLocal`.

If the shows are on a network share, write it as `'\\server\share\Series'`, because letters such as
`Z:` do not exist for such a task. Then open the task and, under *General*, clear *Do not store
password*, so that Windows can log on to the share.

## It looks after itself

Once started, the server needs nobody, on any system:

| What happens | What the server does |
| --- | --- |
| New, changed or deleted files | It looks at the folders every minute and updates the schedule and the guide, once a file is no longer growing. |
| The computer is too slow for the picture | The picture is made simpler or smaller, step by step, and full quality is tried again later. |
| The disk or network share is missing, at startup or later | It waits, checks every 15 seconds and goes on when it is back. With several folders, the shows on the others are aired meanwhile. |
| A damaged file | It is skipped, and tried again at the next scan. |
| FFmpeg crashes or hangs | It is restarted at the same second; after three failures the next episode follows. |
| The graphics encoder stops working | Another encoder is chosen, at worst the processor. |
| The clock was wrong and is corrected (a Raspberry Pi has no battery for it) | The programme moves to the right time. |
| A power cut damages the database | It is set aside as `comedylocal.db.damaged` and a new one is made. The schedule begins again. |
| The server itself ends | As a service, on [Linux](#run-it-as-a-service) or [Windows](#install-on-windows), the system starts it again. |

What happened lately is on the web page, under *Station*, together with the episodes that cannot be
played. The details are in `data/comedylocal.log`, which never grows beyond 3 MB.

## Add the channel to a player

The link is `http://SERVER-ADDRESS:8383/playlist.m3u`, for example
`http://192.168.1.20:8383/playlist.m3u`. The server prints it at startup, and the web page
`http://SERVER-ADDRESS:8383/` has a *Copy* button.

| Address | What it is |
| --- | --- |
| `/` | Web page: now, next, player, control, settings, state of the station, guide for 24 hours |
| `/playlist.m3u` | Channel list (MPEG-TS) |
| `/playlist.m3u?format=hls` | The same list with HLS, for players that prefer it |
| `/epg.xml` | Programme guide (XMLTV) |
| `/logo.png` | Channel logo |
| `/enigma2.sh` | Installer for Enigma2 receivers (Zgemma and others, with OpenATV) |
| `/live/comedylocal.ts` | The channel as MPEG-TS |
| `/live/comedylocal.m3u8` | The channel as HLS |
| `/live/comedylocal-guide.ts`, `.m3u8` | *ComedyLocal Guide*, the channel that shows the programme |
| `/api/status`, `/api/guide`, `/api/health`, `/api/settings` | The same as the web page shows, as JSON |

**Android phone or tablet**: the project has a small player of its own, with the programme under the
picture and full screen; see [android/README.md](android/README.md).

**VLC**: *Media → Open Network Stream…*, paste the link, *Play*. The programme of
the next 24 hours comes with the channel: *Tools → Program Guide*.

**Kodi**: *Add-ons → Install from repository → PVR clients → PVR IPTV Simple Client*. In its
settings, set *M3U playlist URL* to the link and, under *EPG*, *XMLTV URL* to
`http://SERVER-ADDRESS:8383/epg.xml`. Restart Kodi and open *TV*.

**TiviMate**: *Add playlist → M3U playlist → Enter URL*. The guide address is offered from the
playlist; if it is not, add `…/epg.xml` under *Settings → EPG*.

Menu names differ a little between versions of these players.

### Zgemma and other receivers with OpenATV (Enigma2)

Connect to the receiver over SSH or Telnet (user `root`; its address is in the receiver's network
menu) and run this one command there, with the address of your ComedyLocal server:

```sh
wget -qO- http://SERVER-ADDRESS:8383/enigma2.sh | sh
```

The receiver's screen restarts, and the channel list *ComedyLocal* appears among the others (the
bouquets). The channels play like any other: audio and subtitle tracks are chosen with the usual
buttons.

- **Now and next** come with the stream.
- **The guide** for the next 24 hours is fetched by a small plugin, about half a minute after a start
  and then every half hour. *EPG Import* is not needed. The receiver's clock must be right.
- If the server's address changes, run the command again. Give the server a fixed address in the router.
- It refuses to run while the receiver records. Your other lists and settings stay as they are.
- To remove everything: `wget -qO- http://SERVER-ADDRESS:8383/enigma2.sh | sh -s remove`

This was written from the source code of OpenATV and tried on a simulated receiver, not yet on a
real one.

### See what comes next on the TV

There are three ways, and all of them are on by default:

| Way | Where it works |
| --- | --- |
| **The channel *ComedyLocal Guide***, right after the main one in the list | On anything that plays the channel. It shows the next six hours on the screen, turning the page every 12 seconds. |
| **The player's own guide**, from `/epg.xml` | Kodi, TiviMate and other IPTV apps that read XMLTV; OpenATV through its installer. The next 24 hours. |
| **The guide inside the MPEG-TS stream** (DVB EIT) | VLC, and televisions or boxes that read it, with their *Guide* or *Info* button. The next 24 hours, or 300 programmes. Many IPTV apps ignore it. HLS does not have it. |

If your app has no guide button, or the guide stays empty, use the channel. It costs very little:
the page is a still picture, encoded only while somebody watches it, and it never starts the main
channel. `[guide]` in `config.toml` changes its name and number of hours, or turns it off.

A playlist added before this version must be refreshed in the app to show the new channel.

## Change the audio or subtitle language

The channel always has the same tracks: audio *Romanian* and *English*, subtitles *Romanian* and
*English*. The choice belongs to your player and stays valid when the episode changes.

Subtitles are off until you turn them on. To have them on from the start, set `default` under
`[subtitles]` to a language. An app that is itself set to show subtitles may still do so.

| Player | Audio | Subtitles |
| --- | --- | --- |
| VLC | *Audio → Audio Track* | *Subtitle → Sub Track* |
| Kodi | During playback: *OK → Settings (gear) → Audio settings → Audio stream* | *OK → Settings (gear) → Subtitle settings*, enable them and choose the track |
| TiviMate | During playback: *OK*, then the audio track button | *OK*, then the subtitles (CC) button |
| Web page | *Audio* list below the player | *Subtitles* list below the player |

- An episode with a single audio track has it in both places, so there is never silence.
- An episode without subtitles has an empty track. The next one that has them shows them again.
- Audio without a language tag counts as `untagged_language` from `config.toml`. Commentary
  tracks are ignored.

If your player cannot show DVB subtitles, use the HLS list (text subtitles) or set `burn = "ron"`
under `[subtitles]`. That draws them into the picture, **for everybody**.

### Names in the guide

Every entry reads `Sample Show | S01E03 – The First Day`. The name of the show comes from its folder, without
the seasons and release details: `Sample Show S01-09 WEB hevc-grp` becomes *Sample Show*, and `ONE AND A HALF EXAMPLES`
becomes *One and a Half Examples*. If the name is still not right, rename the folder. The title comes from
the file name; `Example.Show.S01E05.mkv` has none, so the guide shows `Example Show | S01E05`.

## Replace the logo

The logo is long and low, see-through, and in the top left corner. `opacity` under `[logo]` makes it fainter
or stronger: `0.84` as delivered, `0` invisible, `1` solid.

Replace `assets/logo.png` with your own PNG, ideally with a transparent background and at least
400 pixels wide. The new logo is picked up at the next episode, and the guide and
web page use the same file. Size, corner, opacity and margins are under `[logo]`. If the file is
missing or damaged, the channel carries on without a logo and the log says so.

## The clip between episodes

After every episode the channel plays `assets/ident.mp4`, a short Full HD clip, without the logo or the
announcement over it. The episode ends, the clip is played in full, and the next episode begins. It is part of the schedule,
so everybody sees it at the same moment, and in the guide it belongs to the episode that follows.

The changes are clean cuts. Only one of the two is ever encoded at a time, so pictures and sound cannot
overlap, and there is no gap between them.

To use your own, replace the file or set `file` under `[ident]`; it may have another length. 1920x1080 at 25 pictures per
second needs no conversion of size or speed. The clip is encoded once more with the settings of the channel, like everything
else, because the stream must never change its format. `between = "shows"` plays it only when another show
begins, `enabled = false` never. If the file is missing or damaged, the channel carries on without it.

## Settings

**On the web page**, under *Channel settings*: which shows are on the channel, their order, how many
episodes in a row, prime time, the hours without programme, the logo, and the announcement of the next episode. Changes apply at once, for
everybody, without a restart. The show on air finishes its episode, unless hours without programme begin.

**Reset progress**, beside each show, makes it start again from its first episode (season 1, episode 1), after a
question to confirm it. The episode on air ends first. The other shows keep their place, and the change is saved at once.

**Prime time**: up to three intervals, such as 19:00–22:00, each with its own show or shows.

- A show chosen for prime time is aired only then. If an interval has several shows, they take turns, with as many
  episodes in a row as set above.
- All the other shows fill the rest of the day in the usual order, and go on after prime time where they were.
- Prime time does not cut an episode: it begins with the first episode after its hour, and the last one that
  begins in it is shown to its end. The guide has the exact times.
- An interval may cross midnight (22:00–01:00), but intervals may not overlap. The same show can be in more than one.
- The hours are those of the server's clock; the page shows it. After changing the computer's time zone, restart ComedyLocal.
- If none of an interval's shows is available, the usual programme is aired. At least one show must stay out of prime time.

**Hours without programme**: an interval, such as 00:00–06:00, in which only the logo is on the screen, in the middle
and without sound.

- They come before every other rule: prime time, the hours of single shows and their episodes a day count only
  outside them. They may cross midnight.
- They begin and end exactly by the server's clock. An episode that is still running is cut there, and aired again in full
  after them. If less than five minutes are left before they begin, no new episode is started and the logo comes that
  much earlier.
- If they are set while they should already be running, the logo comes within seconds.
- The logo is shown even if it is switched off in the corner of the picture. Without a usable logo file, the name of the
  channel takes its place.
- In the guide they are one entry, *No programme*. The stream goes on, so televisions stay connected; it needs far
  less of the computer than an episode.

**Timing of a single show**: under each show, *Timing* has two choices. Either may be left empty, and shows
without them are aired as usual.

- **Episodes a day**, from 1 to 100: a show that few people like can have one, a popular one ten. They are spread
  evenly over the day, or over the show's hours, and fit in between the episodes of the other shows.
- **From … until**: the show begins only in these hours, which may cross midnight. Without a number of episodes, it
  takes over when its hours begin.
- The number is what the schedule aims for. There can be fewer if the hours are too short for them, and more only if
  nothing else is left to air: the channel is never empty.
- Prime time comes first. A show that is in prime time is aired only then, whatever its own hours are; its number of
  episodes a day still counts.
- On the day of the change nothing is made up for: only the rest of the day follows the new rule.

New shows join the guide at its end, up to a day later. *Rebuild the guide* plans everything after
the current block again, so that they come sooner.

**Everything else** is in `config.toml`, with an explanation next to each setting; the original is
[comedylocal/config.example.toml](comedylocal/config.example.toml). Restart after a change. Mistakes
are reported at startup, with the name of the setting. The web page never writes to this file: its
choices are kept in `data/`, and for each setting the last change wins, wherever it was made. To
check the file without starting:

```bash
./start.sh --check
```

The ones you are most likely to want:

| Setting | Default | Meaning |
| --- | --- | --- |
| `[library] media_dirs` | – | Folders with the shows, one or more |
| `[library] exclude` | `[]` | Shows never to air |
| `[library] watch_seconds` | `60` | How often to look for new files; `0` turns it off |
| `[channel] mode` | `"live"` | `"pause"` freezes the channel while nobody is watching |
| `[channel] idle_timeout` | `180` | Seconds without any viewer before FFmpeg stops |
| `[schedule] block_size` | `4` | Consecutive episodes per show |
| `[schedule] rules` | `[]` | Episodes a day and hours of single shows, as on the web page |
| `[off_air] hours` | `""` | Hours without programme, such as `"00:00-06:00"`; as on the web page |
| `[schedule] order` | `"alphabetical"` | Also `"manual"` or `"random"` |
| `[video] width`, `height` | `1920`, `1080` | Size of the picture; Full HD is the maximum |
| `[video] adapt` | `true` | Lower the quality if the computer cannot keep up |
| `[banner] enabled`, `text` | `true`, `"Up next"` | The announcement, the next show and episode, beside the logo |
| `[banner] before_end` | `900` | Seconds before the end of the episode when it appears; in an episode shorter than that, one minute after the beginning. `0` = not then |
| `[banner] seconds`, `fade_seconds` | `10`, `2` | How long it stays, and how long it takes to appear and to vanish |
| `[banner] every_minutes` | `0` | Also every so many minutes from the beginning of an episode (`0` = not) |
| `[ident] enabled`, `between` | `true`, `"episodes"` | The clip after every episode, or only when another show begins (`"shows"`) |
| `[guide] channel`, `hours` | `true`, `6` | The channel that shows the programme on the screen, and how far ahead (1 to 24 hours) |
| `[video] encoder` | `"auto"` | Or `nvenc`, `qsv`, `vaapi`, `amf`, `v4l2m2m` (Raspberry Pi 4), `cpu` |
| `[video] x264_preset` | `"auto"` | Speed or quality when the processor encodes; `"auto"` depends on the computer |
| `[audio] languages`, `[subtitles] languages` | `["ron", "eng"]` | The tracks, in order |
| `[subtitles] default` | `"none"` | Subtitles that are on from the start, e.g. `"eng"` |

## Firewall

Allow port 8383 from the local network only.

Linux with ufw (adjust the network to yours):

```bash
sudo ufw allow from 192.168.0.0/16 to any port 8383 proto tcp
```

Windows: the installation program does it. Without it, in PowerShell as administrator:

```powershell
New-NetFirewallRule -DisplayName "ComedyLocal" -Direction Inbound -Protocol TCP -LocalPort 8383 -Action Allow -Profile Private -RemoteAddress LocalSubnet
```

The Windows network must be marked as *Private*. Do not create any rule in the router.

## Common problems

| Problem | What to do |
| --- | --- |
| *FFmpeg was not found* | Install it, open a new window, or set the paths under `[ffmpeg]`. |
| The player cannot connect | Try `http://SERVER-ADDRESS:8383/` in a browser on that device. If it does not open, it is the firewall, or the device is on a guest Wi-Fi. Do not use `localhost` on another device. |
| Port already in use | ComedyLocal may already run as a service: `./start.sh status`, or the app. Otherwise change `port` under `[server]`, and the link in the player. |
| The channel stutters | See *Station* on the web page. If the picture was lowered, the computer is too slow: try hardware encoding (`Video encoder:` in the log). If not, it is probably the network: on Wi-Fi, lower `bitrate_kbps`. |
| Hardware encoding is not chosen | The log says why each encoder was rejected. On Linux check the driver and the `render` group (`video` on a Raspberry Pi). |
| A show is missing | Look at *Station* on the web page for episodes that cannot be played, and at *Channel settings* for shows that are switched off. New files enter the guide at its end; press *Rebuild the guide* to see them sooner. |
| No subtitles | They are off at first: turn the track on in the player. The name of an external file must begin with the name of the video. Otherwise see `burn` above. |
| Wrong letters in subtitles | Save the file as UTF-8. |
| Times in the player's guide are wrong | Check the clock and time zone of the player's device, and the clock of the server. |
| Times on the *ComedyLocal Guide* channel or in the *Up next* announcement are wrong | They use the time zone of the server. On Linux: `sudo timedatectl set-timezone Europe/Madrid` (yours), then restart ComedyLocal. |
| The TV shows no programme | Refresh the playlist in the app and use the channel *ComedyLocal Guide*. |
| *Next episode* seems late | Players hold a few seconds of video, and about 8 more were already sent. |
| The buttons on the web page are refused | Open the page by the server's IP address or its name in your network. Names from the internet are refused, because a hostile web site could use one. |
| Windows: *The service may not be allowed to read …* | Give the account `NT SERVICE\ComedyLocal` permission to read that folder, or move the shows out of your personal folders. |
| Something else | Start with `--verbose`, which also logs FFmpeg's messages. The *Log* page of the app can copy a report. |

## How it works

```text
schedule (SQLite) → one FFmpeg per episode → splicer → ring buffer → MPEG-TS viewers
                    picture, logo, audio       ↑     → packager    → HLS viewers
                                    subtitles (Pillow → DVB / WebVTT)
```

**Continuous time between episodes.** Each episode has its own FFmpeg process, whose output starts
again from zero. Players take such a jump badly: they freeze, or lose sync. So viewers never get
FFmpeg's stream directly. A small MPEG-TS splicer in Python sits in between:

- It writes its own channel tables, which never change, so the player always sees the same picture,
  two audio and two subtitle tracks, whatever the file contains.
- It moves all timestamps to one endless 90 kHz clock. The first picture of an episode comes
  exactly one frame (3600 ticks at 25 fps) after the last picture of the previous one.
- Audio frames (21.3 ms) do not line up with pictures (40 ms). Frames that would overlap at the
  joint are dropped, and the rest is moved by at most 11 ms, so the sound is also regular.
- It adds the programme itself, as the DVB tables that digital television uses (EIT, TDT).
- Continuity counters keep counting, and every episode begins with a key frame.

`tests/test_splice.py` joins three very different files (two audio tracks with subtitles → one
untagged track without subtitles at another size and frame rate → an old AVI) and checks that
**every** picture and audio step is exactly the same length, that nothing fails to decode, and that
sound, picture and subtitles are still in sync.

**Subtitles.** FFmpeg cannot turn text subtitles into DVB subtitles, so ComedyLocal draws the text
with Pillow, encodes it as DVB subtitles itself, and keeps the result in `data/cache`. This happens
in the background and never delays the picture. HLS gets the same text as WebVTT.

**Slow viewers.** Each viewer reads from a shared buffer. One that falls more than about 30 seconds
behind is disconnected; the others never notice.

**Failures.** If FFmpeg stops unexpectedly it is restarted at the right position. After three
failures on the same episode, the channel moves on to the next one.

**A computer that is too slow.** Normally about 8 seconds are ready in advance. If this reserve is
used up and keeps shrinking, FFmpeg is started again at the same place with lighter settings: first
a faster x264 preset, then two thirds and finally half of the size. Full quality is tried again at
the beginning of an episode, after half an hour, and less and less often if it fails.

## Choices made

Where the wishes left room, the simple solution was chosen:

- The port is 8383 and the interface is in English. Subtitles and audio are whatever your files have.
- New shows join at the next round. A new episode of a show already in rotation is aired when its
  turn comes.
- Subtitles made of pictures exist only in MPEG-TS; HLS has no format for them.
- DVB has no "default subtitle" mark: a language set as `default` is listed first, and the player decides
  whether to turn it on. HLS does have the mark.
- Files that do not say how their colours are stored are taken for what players assume: BT.709 in HD,
  BT.601 in SD.
- HDR films are not tone-mapped, so they look a little washed out.
- If a show vanishes and comes back, for example because its disk was away, the guide is planned again
  and the show goes on where it was.
- `data/` contains only the schedule, the choices made on the web page and caches. Delete it to start from scratch.
- Hardware encoders are tested by encoding *and* decoding a sample, because a driver may report
  success and still write pictures that cannot be played.

## Tests

The tests make their own clips with FFmpeg:

```bash
.venv/bin/python -m pip install -r requirements-dev.txt && .venv/bin/python -m pytest
```

Tested on Ubuntu with Python 3.14 and FFmpeg 8.0, with x264 and with VAAPI on an AMD card, and the
web page in Chromium. VLC 3.0.23 on Linux plays both channels and reads the guide in the stream.
The service was checked with systemd's own checker and `start.sh` with stand-ins for the system commands.
The Windows version was installed, updated, run as a service and removed in Wine 10, a program that imitates Windows.
The app was tried on a virtual Linux screen, with stand-ins for systemd and the password window.
The Android player was tried on an emulated phone with Android 16.
**Not tested yet:** a real Windows, a real Android phone, the app on a real Linux desktop, NVENC, Quick Sync, AMF, real Raspberry Pi 4 and 5, Kodi, TiviMate and real
televisions. Reports are welcome.

## Alternatives

Looked at before writing this one. They are bigger, and better if you want many channels:

- [ErsatzTV](https://github.com/ErsatzTV/legacy) and its successor [ErsatzTV Next](https://github.com/ErsatzTV/next)
- [Tunarr](https://tunarr.com/)
- [dizqueTV](https://github.com/vexorian/dizquetv)
- [ffplayout](https://github.com/ffplayout/ffplayout), for 24/7 broadcasting

They normally choose one audio language on the server, or draw the subtitles into the picture. The
reason for this project is that every viewer can choose both, in an ordinary IPTV player.

## Licence

[MIT](LICENSE). Included third-party files: the DejaVu Sans Bold font
([licence](comedylocal/fonts/LICENSE-DejaVu.txt)) and [hls.js](https://github.com/video-dev/hls.js)
([Apache 2.0](comedylocal/static/hls.LICENSE.txt)).
