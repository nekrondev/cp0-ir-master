# IR Master

**English** | [简体中文](README.zh-CN.md)

<p align="center">
  <img src="store/icon.png" alt="IR Master Icon" width="128" />
</p>

An all-in-one, framebuffer-native infrared remote and learner for **M5Stack CardputerZero** (Raspberry Pi CM0). No browser, no web server, no background daemon: draws 320×170 RGB565 straight to `/dev/fb0`, reads the on-board TCA8418 keyboard directly, and transmits/captures raw IR waveforms via `/dev/lirc0` and `/dev/lirc1`.

> **Attribution**: Derived from @RealOuO's [RealOuO/czirremote](https://github.com/RealOuO/czirremote) (v1.1.2, Apache-2.0). Retaining its native framebuffer core, Xiaomi IRDB client, stateful AC encoder, and GB2312 pinyin table, IR Master adds a complete UX redesign and new pairing, matching, and raw learning capabilities tailored to CardputerZero's 320×170 screen and physical keyboard.

---

## Screenshots

| 2×2 Scene Dashboard | My Remotes (Category Tabs + Room Tags) | Smart Pairing (Manual Multi-Key Pruning) |
|---|---|---|
| ![home](store/shots/01-home.png) | ![my-remotes](store/shots/02-my-remotes.png) | ![pairing](store/shots/03-pairing.png) |

| 3×3 Remote | Quick Learning | Override or Restore a Key |
|---|---|---|
| ![remote](store/shots/04-remote.png) | ![quick-learn](store/shots/05-quick-learn.png) | ![override](store/shots/06-override.png) |

---

## What's new in v1.0.1

- **Single keys and overrides.** Preview, shortcuts and overrides now replay the correct waveform. Press `R` on a standard online remote, select an actual key with `4/5`, then press `6` to capture. Press `5` to preview and `6` to save. To restore an overridden key, select it and press `8` then `6`. Legacy aliases apply only to unambiguous matches. Stateful AC remotes use complete frames.
- **Resume learning.** Full-remote learning pauses after seven unsuccessful attempts. Use `4` to resume, `7` to record again or `8` to exit. A failed write keeps the waveform in memory for retry with `6`. Press `R` on a learned remote or its entry in My Remotes to resume at the first missing key.
- **Verify before saving.** Press `5` to send each test, then `6` for a response or `7` for no response. The verification page lets you change the key with `4`, cycle ambiguous candidates with `Tab` or exit without saving with `8`.
- **Favorites and offline use.** The list can exceed 24 entries. Save, replace, rename and delete operations update the list after a successful write. Favorites retain a local codebook under `codebooks/` in the data directory. Opening an older favorite imports a usable cached copy. Invalid refreshes preserve usable data.
- **Controls.** Only a held navigation key accelerates. Volume supports repeat. Confirm, power and save respond once per press. AC encoding and transmission follow input order. The AC panel distinguishes target, sent and failed. Check the appliance for its actual state.

## Key Features

- **2×2 Scene Dashboard**: Consolidates low-frequency recent history into a unified **My Remotes** hub, with instant access via keys `4`–`7` (**My Remotes**, **Smart Pairing**, **Key-ID Match**, **IR Learning**) and `8` for all categories.
- **Smart Pairing (No Original Remote)**: Manual tap-to-emit pacing (no timed auto-skip mistakes) with step-back undo (`4`). Once power reacts, dynamically picks the highest-information-gain distinguishing keys (OK / Menu / Volume) to narrow the candidate list across 13 categories.
- **Key-ID Match (Have Original Remote)**: Press your original power button once to scan local cached brands; on a miss, keeps the waveform for a 3-way fallback (Top-5 brands / Pick brand / Hand off to learning). Multi-set matches automatically run 2nd-stage distinguishing-key refinement (or switch to emit-test with key `5` if a key on the original remote is broken).
- **Lossless IR Learning & Per-Key Override**: Captures raw timings via `/dev/lirc1` MODE2 and replays directly via `/dev/lirc0` PULSE with zero lossy re-encoding:
  - **Record a Single Key**: Test-fire immediately, then save as a one-tap shortcut in My Remotes, **override any single misbehaving key on an existing online/learned remote**, or start a new full remote.
  - **Clone a Full Remote**: Category-guided learning with automatic capture retry on timeout.
- **Unified My Remotes**: Merges online, learned, and single-key shortcuts with dynamic category tabs, code-ID badges (`#231`), duplicate-save guard (overwrite / save-as-new / try-only), quick room-prefix renaming (`7`), and 3-second confirm delete (`8`).
- **Ergonomic Controls & Instant Search**: Always-visible top search bar on the category screen (preserving full categories while matching hot brands directly), TAB-free pinyin-initial filtering on the brand screen, split-hand 3×3 remote controls (`F/X/Z/C + Enter` cursor + `U/B/H/K/J` direct D-pad + `N`/`Y`/`I`/`V`), and category-adaptive footers across all 13 categories.
- **Fast & Offline-Ready**: In-memory waveform cache with direct `/dev/lirc0` PULSE writes; paired remotes work completely offline.

---

## Installation & Build

- **Hardware**: M5Stack CardputerZero (Pi CM0) with 320×170 display, TCA8418 keyboard, and `/dev/lirc0` + `/dev/lirc1`.
- **Runtime**: `python3 (>= 3.11)`, `python3-pil`, `python3-numpy`, `luajit`, `v4l-utils`, `openssl`, `fonts-noto-cjk`. Runs as a regular non-root user (`video`/`input` groups).

```sh
sudo dpkg -i cp0-ir-master_1.0.1+i18n5_arm64.deb
```

Exit IR Master before upgrading. Reopen it from APPLaunch and check for `v1.0.1` on the home screen.

Appears in APPLaunch as **IR Master** (independent package `cp0-ir-master` with isolated directories `~/.config/cp0-ir-master/`, `~/.local/share/cp0-ir-master/`, and `~/.cache/cp0-ir-master/`).

### Import Flipper Zero remotes

On **IR Learning** (`7`), press `8` **Import** to open a file browser and pick a Flipper Zero `.ir` file. It becomes a normal entry under **My Remotes**: send, rename and delete work as usual. `Enter` opens a folder or imports a file, `Z`/`C` page, `Esc` goes back. Mounted USB drives are listed on the first page.

- Raw signals and all Flipper protocols: NEC, NECext, NEC42, NEC42ext, Samsung32, RC5, RC5X, RC6, SIRC, SIRC15, SIRC20, Kaseikyo, RCA, Pioneer. Each key keeps its own carrier frequency.
- The category is guessed from the file and folder names (e.g. `TVs/`, `ACs/`).
- Limits: 1 MB and 120 keys per file. Signals that cannot be used are skipped and counted.

### Identify a remote with the Flipper database

**Key-ID Match** (`6`) → **Flipper database** finds out which known remotes send the same signals as yours. Aim your remote at the Zero and briefly press any key, then a few more. The list shows how many of your keys each remote contains (`3/3` = all). `Enter` imports the selected one into **My Remotes**. After a missed match, the recorded Power key can be taken over directly.

- The [Flipper-IRDB](https://github.com/Lucaslhm/Flipper-IRDB) collection (CC0, about 9,000 files) is not part of the package. On first use the app downloads it (about 21 MB) and builds an index; after that everything works offline. Without network on the device, copy GitHub's `Flipper-IRDB-main.zip` to the home folder, `~/Downloads` or the top folder of a mounted USB drive. `R` updates the database.
- Many models share the same codes, so a match means "compatible", not "this exact model". Unusual keys (Input, Netflix) narrow the list fastest.
- Air conditioners send their whole state with every key press and rarely match.

### Language

Press `L` on the home screen to switch between **Auto**, **中文** and **English**. The choice is saved and applies immediately. With Auto, the UI follows the system locale: Chinese for any `zh_*` locale, English for everything else. It reads `LC_ALL`, `LC_MESSAGES`, `LANG` and `LANGUAGE`, then `/etc/default/locale` and `/etc/locale.conf` if the launcher passes no locale. Set `CP0_IR_LANG=en` or `CP0_IR_LANG=zh` to override. Saved remotes work in both languages. Translations live in `src/i18n_en.py`.

### Build & Offline Tests

```sh
git clone https://github.com/wl4s5n/cp0-ir-master.git
cd cp0-ir-master
bash packaging/build_deb.sh
python3 -m unittest discover -s tests -p 'test_*.py' -v
```

---

## Keymap Quick Reference

| Keys | Lists / Home | Remote Screen |
|---|---|---|
| `4`–`8` | Bottom 5 actions (Home direct shortcuts) | Category-adaptive quick IR keys |
| `F` / `X` / `Z` / `C` | Move / page (`Z`/`C` switches category tabs in My Remotes) | Move grid cursor (no IR transmit) |
| `Enter` | Open / fire single-key shortcut | Emit selected grid key |
| `U` / `B` / `H` / `K` / `J` | Direct pinyin-initial filter on category & brand screens | Directly emit Up / Down / Left / Right / OK |
| `N` / `Y` / `I` / `V` | Direct pinyin-initial filter on category & brand screens | Directly emit Back / Custom 1 / 2 / 3 |
| `R` | Resume the selected learned remote | Override or restore an online key, or resume a learned remote |
| `Tab` | Switch My Remotes tab / clear filter | Cycle backup code sets in group |
| `Esc` | Clear search / go back | Go back |
| `Backspace` | Delete search or rename character | Directly emit IR Back |

---

## Acknowledgements, Disclaimer & License

- Derived from @RealOuO's [RealOuO/czirremote](https://github.com/RealOuO/czirremote) (Apache-2.0); see [NOTICE](NOTICE) and [packaging/copyright](packaging/copyright).
- IRDB protocol knowledge (`miir.py`) referenced from [ysard/mi_remote_database](https://github.com/ysard/mi_remote_database) (AGPL-3.0; **no code copied**). The stateful AC encoder (`kkac.py`) is inherited from `RealOuO/czirremote` (originally ported from [halifox/android_xiaomi_ir_lab](https://github.com/halifox/android_xiaomi_ir_lab) and `libkksdk` notes).
- **Network & Data**: Connects to Xiaomi IRDB endpoints when fetching device categories, brands or code sets and checks connectivity via port 53 (`223.5.5.5` / `1.1.1.1`); **no personal data is uploaded**. Online code lookups depend on a third-party service and are not guaranteed indefinitely, while locally stored code sets and learned remotes work offline.
- **AC Coverage & Safety**: Stateful AC support varies by manufacturer protocol and may not cover every model or mode; AC checksum Lua scripts run locally in a restricted sandbox (no filesystem/network access, 5-second timeout).
- **Disclaimer**: Personal open-source project not affiliated with or endorsed by Xiaomi or M5Stack. No third-party IR code tables are bundled or redistributed; codes are fetched on demand by the user's device and cached locally for personal use with your own appliances only.
- License: [Apache License 2.0](LICENSE)
