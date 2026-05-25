# pweq

A tiny GUI to **draw an EQ curve and generate a PipeWire config** for one or
more output devices. Single Python file, standard library only (tkinter) — no
numpy, no matplotlib, no Qt.

![pweq](screenshot.png)

It emits a `module-filter-chain` drop-in using PipeWire's `param_eq` builtin, so
the whole EQ is **one node per sink** (not 32 nodes + 30 links), and the mono
chain auto-duplicates across FL/FR. A 16-band stereo EQ is ~25 lines of config.

## Why

Most PipeWire EQ configs are hand-written or exported from EasyEffects/AutoEQ
and are huge and per-machine. `pweq` lets you:

- drag a curve on a log-frequency chart and see the **real combined response**,
- point it at **your own** output sinks (auto-detected), so it works for anyone
  with different hardware,
- get a minimal config that's easy to read and commit.

## Requirements

- PipeWire **1.0+** (for the `param_eq` builtin). Check with `pipewire --version`.
- Python 3 with **tkinter**
  - Void: `xbps-install python3-tkinter`
  - Debian/Ubuntu: `apt install python3-tk`
  - Arch: `pacman -S tk`
  - Fedora: `dnf install python3-tkinter`
- `pw-dump` (ships with PipeWire) for the sink auto-detector.

## Install

It's a single file — clone and run it, or symlink it onto your `PATH`:

```bash
git clone https://github.com/zarnuq/pweq ~/.local/src/pweq
ln -s ~/.local/src/pweq/pweq-gen.py ~/.local/bin/pweq-gen.py
```

If you manage dotfiles with GNU Stow, you can let it own the symlink instead
(stow's default ignore list skips the README/LICENSE/.git, so only the script
is linked):

```bash
stow --dir ~/.local/src --target ~/.local/bin pweq
```

## Usage

```bash
pweq-gen.py        # or ./pweq-gen.py from the clone
```

1. **Draw the curve.** Each dot is a band. Drag it up/down to set gain (the
   frequency is locked). Double-click empty space to add a band, right-click a
   dot to remove it. `Flatten` zeroes everything; `Load…` imports an existing
   `.conf` to tweak.
2. **Smooth fit** (on by default). The dots become *targets the curve passes
   through*; a least-squares solver computes the actual filter gains so the
   realized response follows your dots without ripple or overshoot. Lower the
   **Q** for a smoother curve — with fit on, low Q no longer overshoots.
3. **Add your sinks.** Under *Sources*, click `Detect…` to list your hardware
   outputs (`pw-dump`) and pick one — it fills in `target.object` for you. Each
   source becomes its own EQ sink (`effect_input.eq_<id>`).
4. **Generate.** Writes to `~/.config/pipewire/pipewire.conf.d/sink-eq.conf`
   (editable), backing up any existing file to `.bak`. Then:

   ```bash
   systemctl --user restart pipewire    # or re-login
   wpctl status | grep effect_input.eq_ # verify the sinks exist
   ```

   Apps connect to the `effect_input.eq_<id>` sink (set it default in
   `pavucontrol`/`wpctl`) and get EQ'd before reaching the hardware.

## How the curve math works

- The chart's response line is the sum of RBJ peaking-biquad magnitude responses
  — exactly what a cascade of `bq_peaking` filters produces.
- **Smooth fit** solves `minimize ||M·g − target||² + λ‖g‖²`, where `M[i][j]` is
  the per-dB shape of band *j* at frequency *i*. The ridge term `λ` keeps the
  solve stable at any Q. The solved gains `g` are what gets written.

## License

MIT — see [LICENSE](LICENSE).
