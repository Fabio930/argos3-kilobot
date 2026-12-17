"""Hybrid plots: ARGoS time series next to the boxplots of the agent-based (Python) model.

In every panel:
  - the ARGoS density of the best option (rho*) for spatial correlation 0 (black)
    and 1 (red), with its 95% CI band, and the dashed buffer size (||B||) of the same color;
  - after the end of the curves, two boxes of the Python model with the m of the column
    (same color, told apart by the hatch): on the left the final rho* of every run; on the right, hatched,
    the mean buffer of an agent (summary Parquet files, normalised by n_agents - 1) over
    the last PY_BUFFER_LAST_FRACTION of the steps, with the mean of its 95% CI as half height;
  - an inset with the same for the second eta of that number of options.

Two kinds of images, in proc_data/images/:
  hybrid/options_<n>/rebroadcast_<r>/timeout_<s>s_python_mt<mt>.png/.pdf
      one per (options, rebroadcast, message timeout): columns = m of ARGoS,
      rows = control functions (static r, r(q)=q, p(q,x0));
  hybrid_condensed/options_<n>_rebroadcast_<r>.png/.pdf
      one per (options, rebroadcast): columns = m of ARGoS, rows = control functions,
      each with a sub-row per message timeout.
Every panel has the same size, whatever the size of the grid.

The values to leave out of each kind of image are set in plot_config.json
(by default everything in the data is drawn).

The Python boxes of a panel come from the runs of the same setting: message timeout
matched through MSG_TIME_MAP, quorum minimum 5, same initial distribution, same
control function and value. When the ARGoS eta is not in the Python grid, the two
Python eta values around it (+-0.02) are averaged run by run. Python has no space,
so the boxes are the same for both spatial correlations.

The ARGoS data is read from proc_data/<metric>/*resume_*.csv (or .pkl) a few rows at a
time, the Python data one row group at a time (python_final.py): memory stays low.

Usage, from the folder with proc_data (pyarrow is needed for the Python data):
  python3 analysis/plot_results.py [--python-data DIR] [--config FILE]
"""
import argparse, json, os, logging
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from scipy import stats
from pathlib import Path
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

import python_final

logging.getLogger('matplotlib').setLevel(logging.WARNING)
logging.getLogger('PIL').setLevel(logging.WARNING)
plt.rcParams.update({"font.size": 18})

# ARGoS mean message lifetime (s) -> Python message_timeout (decisions); a decision every 5.1 s
MSG_TIME_MAP = {14: 3, 29: 6, 59: 12, 120: 24, 242: 48}
PY_QUORUM_MIN = 5            # min_quorum_length of the kilobots (bestN.c)
PY_ETA_HALF_STEP = 0.02      # Python eta grid step is 0.04
ETAS_BY_OPTIONS = {2: (0.5, 0.4), 5: (0.8, 0.7)}   # (main panel, inset)

CORR_COLORS = {0: 'black', 1: 'tab:red'}
PY_BOX_COLOR = 'lightgray'   # both agent-based boxes: only the hatch tells them apart
PANEL_W, PANEL_H = 4.0, 3.0  # inches, the same in every image
TICKS_PER_S = 10
# One point per second is kept for plotting (always with the last one): a panel is ~800 px wide
PLOT_STRIDE = 10

DEFAULT_CONFIG = "plot_config.json"
GRIDS = ("standard", "condensed")
EXCLUDE_KEYS = {"options": int, "spatial_correlation": float, "rebroadcast": int, "msg_timeout": int,
                "m": int, "r": float, "sp": float}

##################################################################################
# 1. CONFIG
##################################################################################

def load_plot_config(path: str) -> dict:
    """For every kind of image, the values to leave out (empty: everything is drawn)."""
    if path and not os.path.exists(path) and not os.path.isabs(path):
        # not in the working directory: use the copy next to this script
        here = os.path.join(os.path.dirname(os.path.abspath(__file__)), path)
        if os.path.exists(here):
            path = here
    cfg = {}
    if path and os.path.exists(path):
        with open(path) as f:
            cfg = json.load(f)
        logging.info(f"Plot config: {os.path.abspath(path)}")
    else:
        logging.info(f"No plot config {path}: everything is drawn")
    out = {}
    for grid in GRIDS:
        exclude = (cfg.get(grid) or {}).get("exclude") or {}
        unknown = set(exclude) - set(EXCLUDE_KEYS) - {"direct"}
        if unknown:
            raise ValueError(f"Unknown keys in '{grid}.exclude' of {path}: {sorted(unknown)} "
                             f"(allowed: {sorted(EXCLUDE_KEYS) + ['direct']})")
        sel = {k: {round(cast(v), 3) for v in (exclude.get(k) or [])} for k, cast in EXCLUDE_KEYS.items()}
        sel["direct"] = bool(exclude.get("direct", False))
        out[grid] = sel
    return out

def _excluded(value, values) -> bool:
    return pd.notnull(value) and round(float(value), 3) in values

def row_configs(coh: pd.DataFrame, exclude: dict) -> list:
    """Rows of a figure: static r ascending, then linear, then polynomial x0 ascending."""
    rows = []
    for v in sorted(coh.loc[coh['function'] == 'static', 'control_par'].dropna().unique()):
        if not _excluded(v, exclude['r']):
            rows.append({'label': rf'$r={v:g}$', 'func': 'static', 'ctrl': round(float(v), 3)})
    if not exclude['direct'] and (coh['function'] == 'linear').any():
        rows.append({'label': r'$r(q)=q$', 'func': 'linear', 'ctrl': 0.0})
    for v in sorted(coh.loc[coh['function'] == 'polynomial', 'control_par'].dropna().unique()):
        if not _excluded(v, exclude['sp']):
            rows.append({'label': rf'$p(q,{v:g})$', 'func': 'polynomial', 'ctrl': round(float(v), 3)})
    return rows

def _kept(values, excluded) -> list:
    return [v for v in sorted({v for v in values if pd.notnull(v)}) if not _excluded(v, excluded)]

##################################################################################
# 2. ARGOS DATA
##################################################################################

def m_array_from_cell(cell_value) -> np.ndarray:
    if cell_value is None:
        return np.array([], dtype=np.float32)
    if isinstance(cell_value, (float, int, np.number)):
        return np.array([float(cell_value)], dtype=np.float32)
    if isinstance(cell_value, np.ndarray):
        return cell_value.astype(np.float32, copy=False)
    if isinstance(cell_value, (list, tuple)):
        return np.asarray([np.nan if v is None else v for v in cell_value], dtype=np.float32)
    if isinstance(cell_value, str):
        clean = cell_value.replace('[', ' ').replace(']', ' ').replace(',', ' ').replace('None', 'nan')
        return np.fromstring(clean, dtype=np.float32, sep=' ')
    raise ValueError(f"Unsupported data type in cell: {type(cell_value).__name__}")

NUMERIC_COLS = ['n_options', 'spat_corr', 'communication', 'hop_count', 'msg_exp_time', 'n_runs', 'eta',
                'control_par', 'vote_msg', 'init_distr', 'option_id']

def _clean_rows(df: pd.DataFrame, keep_row) -> pd.DataFrame:
    """Types of the setting columns, rows chosen by keep_row, series as float32 arrays."""
    df = df.drop(columns=[c for c in ('setting',) if c in df.columns])
    if 'hop_count' not in df.columns:  # files written before hop_count was stored
        df['hop_count'] = np.where(pd.to_numeric(df['communication'], errors='coerce') == 1, 1, 0)
    if 'option_id' not in df.columns:
        df['option_id'] = np.nan
    for col in NUMERIC_COLS:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce')
    df['eta'] = df['eta'].round(3)
    df['control_par'] = df['control_par'].round(3)
    df['function'] = df['function'].astype(str).str.strip().str.lower()
    df = df[keep_row(df)].copy()
    if df.empty:
        return df
    data = [m_array_from_cell(v) for v in df['data']]
    if 'ci95' in df.columns:
        ci = [m_array_from_cell(v) for v in df['ci95']]
    elif 'std' in df.columns:
        # Old files: std across runs -> half-width of the 95% CI
        n = df['n_runs'].fillna(1).astype(int).clip(lower=2)
        ci = [(stats.t.ppf(0.975, k - 1) * m_array_from_cell(s) / np.sqrt(k)).astype(np.float32)
              for s, k in zip(df['std'], n)]
        df = df.drop(columns=['std'])
    else:
        ci = [np.full(len(d), np.nan, dtype=np.float32) for d in data]
    # Points kept for plotting: one every PLOT_STRIDE ticks, plus the last one
    df['n_ticks'] = [len(d) for d in data]
    idx = [_plot_points(len(d)) for d in data]
    df['x'] = idx
    df['data'] = [d[i] for d, i in zip(data, idx)]
    df['ci95'] = [c[i[i < len(c)]] for c, i in zip(ci, idx)]
    return df

def _plot_points(n: int) -> np.ndarray:
    if n == 0:
        return np.array([], dtype=np.int32)
    return np.unique(np.r_[np.arange(0, n, PLOT_STRIDE), n - 1]).astype(np.int32)

def load_argos_metric(metric: str, keep_row, proc_dir: str = "proc_data") -> pd.DataFrame:
    """Rows of one ARGoS metric chosen by keep_row, read a few rows at a time."""
    base_path = Path(os.path.abspath("")) / proc_dir / metric
    pkl = {p.stem: p for p in base_path.glob("*resume_*.pkl")}
    csv = {p.stem: p for p in base_path.glob("*resume_*.csv")}
    frames = []
    for stem in sorted(set(pkl) | set(csv)):
        file_path = pkl.get(stem, csv.get(stem))  # a .pkl wins over the .csv of the same name
        try:
            if file_path.suffix == ".pkl":
                df = pd.read_pickle(file_path)
                parts = [_clean_rows(pd.DataFrame(df), keep_row)]
            else:
                parts = [_clean_rows(chunk, keep_row) for chunk in pd.read_csv(file_path, sep="\t", chunksize=20)]
            parts = [p for p in parts if not p.empty]
            if parts:
                frames.append(pd.concat(parts, ignore_index=True))
            logging.info(f"{metric}: {sum(len(p) for p in parts)} rows from {file_path.name}")
        except ModuleNotFoundError as e:
            logging.error(f"Cannot load {file_path.name} ({e}): it was written with another numpy version.")
        except Exception as e:
            logging.error(f"Error loading {file_path.name}: {e}")
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    if 'arena' not in df.columns:
        df['arena'] = ''
    df['arena'] = df['arena'].fillna('').astype(str)
    return df

def argos_settings(metric: str = "cohesion", proc_dir: str = "proc_data") -> pd.DataFrame:
    """Control function, parameter and eta of every ARGoS row, without reading the series."""
    base_path = Path(os.path.abspath("")) / proc_dir / metric
    cols = ['function', 'control_par', 'eta', 'vote_msg']
    frames = []
    for file_path in sorted(base_path.glob("*resume_*.csv")):
        frames.append(pd.read_csv(file_path, sep="\t", usecols=cols))
    for file_path in sorted(base_path.glob("*resume_*.pkl")):
        frames.append(pd.DataFrame(pd.read_pickle(file_path))[cols])
    if not frames:
        return pd.DataFrame(columns=cols)
    df = pd.concat(frames, ignore_index=True)
    df['function'] = df['function'].astype(str).str.strip().str.lower()
    df['control_par'] = pd.to_numeric(df['control_par'], errors='coerce').round(3)
    df['eta'] = pd.to_numeric(df['eta'], errors='coerce').round(3)
    return df

def keep_row_for(cfg: dict, metric: str):
    """Rows needed by at least one kind of image (cohesion: only the best option, option_id 0)."""
    cols = {"options": "n_options", "spatial_correlation": "spat_corr", "rebroadcast": "communication",
            "msg_timeout": "msg_exp_time", "m": "vote_msg"}

    def keep(df):
        wanted = pd.Series(False, index=df.index)
        for grid in GRIDS:
            ex = cfg[grid]
            ok = pd.Series(True, index=df.index)
            for key, col in cols.items():
                if ex[key] and col in df.columns:
                    ok &= ~df[col].round(3).isin(ex[key])
            static = df['function'] == 'static'
            poly = df['function'] == 'polynomial'
            ok &= ~(static & df['control_par'].isin(ex['r']))
            ok &= ~(poly & df['control_par'].isin(ex['sp']))
            if ex['direct']:
                ok &= df['function'] != 'linear'
            wanted |= ok
        if metric == "cohesion":
            wanted &= df['option_id'] == 0
        return wanted
    return keep

##################################################################################
# 3. PYTHON (AGENT-BASED) BOXES
##################################################################################

def _python_eta_candidates(eta: float) -> list:
    return [round(eta, 3), round(eta - PY_ETA_HALF_STEP, 3), round(eta + PY_ETA_HALF_STEP, 3)]

class PythonBoxes:
    """Per-run Python values for an ARGoS panel, cached by setting."""

    def __init__(self, py: pd.DataFrame):
        self.cache = {}
        if py is None or py.empty:
            self.groups = {}
            return
        keys = ['n_options', 'init_value', 'msg_time_exp', 'msg_per_step', 'function', 'control_par', 'eta']
        # Initialization 'a' (or none): the one used by the ARGoS arena
        sel = py[py['init_mode'].astype(str).isin(['a', ''])]
        self.groups = {self._key(*k): g.set_index('run_id')[['v0', 'vmax']]
                       for k, g in sel.groupby(keys, observed=True)}

    @staticmethod
    def _key(n_opts, init, mt, m, func, ctrl, eta):
        return (int(n_opts), round(float(init), 3), int(mt), int(m), str(func), round(float(ctrl), 3), round(float(eta), 3))

    def _per_run(self, n_opts, init, mt, m, func, ctrl, eta, eta_target):
        group = self.groups.get(self._key(n_opts, init, mt, m, func, ctrl, eta))
        if group is None or group.empty:
            return None
        # One value per run: the best option, or the winning option when every option is equal
        symmetric = np.isclose(eta_target, (n_opts - 1.0) / n_opts, atol=1e-3)
        if symmetric:
            return group['vmax']
        return group['v0'] if group['v0'].notna().any() else None

    def box(self, n_opts, init, argos_msg_time, m, func, ctrl, eta_target):
        mt = MSG_TIME_MAP.get(int(argos_msg_time)) if pd.notnull(argos_msg_time) else None
        if mt is None or not self.groups or pd.isnull(init):
            return np.array([])
        cache_key = (n_opts, init, mt, m, func, ctrl, eta_target)
        if cache_key in self.cache:
            return self.cache[cache_key]
        exact = self._per_run(n_opts, init, mt, m, func, ctrl, eta_target, eta_target)
        if exact is not None:
            values = exact.dropna().to_numpy()
        else:
            # ARGoS eta not in the Python grid: average of the two eta values around it, run by run
            lo = self._per_run(n_opts, init, mt, m, func, ctrl, eta_target - PY_ETA_HALF_STEP, eta_target)
            hi = self._per_run(n_opts, init, mt, m, func, ctrl, eta_target + PY_ETA_HALF_STEP, eta_target)
            if lo is None or hi is None:
                values = np.array([])
            else:
                both = pd.concat([lo, hi], axis=1, join='inner').dropna()
                values = both.mean(axis=1).to_numpy()
        self.cache[cache_key] = values
        return values

# Fraction of the last Python steps that make the buffer box
PY_BUFFER_LAST_FRACTION = 0.1

class PythonBuffers:
    """Mean buffer of an agent over time in the Python model and its 95% CI (normalised by n_agents - 1), by setting."""

    def __init__(self, curves: pd.DataFrame):
        self.cache = {}
        self.curves = {}
        if curves is None or curves.empty:
            return
        sel = curves[curves['init_mode'].astype(str).isin(['a', ''])]
        has_ci = 'ci95' in sel.columns
        for row in sel.itertuples(index=False):
            key = PythonBoxes._key(row.n_options, row.init_value, row.msg_time_exp, row.msg_per_step,
                                   row.function, row.control_par, row.eta)
            mean = np.asarray(row.curve, dtype=np.float32)
            ci = (np.asarray(row.ci95, dtype=np.float32) if has_ci and row.ci95 is not None
                  else np.full_like(mean, np.nan))
            self.curves[key] = (mean, ci)

    def curve(self, n_opts, init, argos_msg_time, m, func, ctrl, eta_target):
        """(mean, ci95) series of a panel, or None."""
        mt = MSG_TIME_MAP.get(int(argos_msg_time)) if pd.notnull(argos_msg_time) else None
        if mt is None or not self.curves or pd.isnull(init):
            return None
        cache_key = (n_opts, init, mt, m, func, ctrl, eta_target)
        if cache_key not in self.cache:
            get = lambda eta: self.curves.get(PythonBoxes._key(n_opts, init, mt, m, func, ctrl, eta))
            found = get(eta_target)
            if found is None:
                # ARGoS eta not in the Python grid: mean of the series of the two eta values around it
                lo, hi = get(eta_target - PY_ETA_HALF_STEP), get(eta_target + PY_ETA_HALF_STEP)
                if lo is not None and hi is not None:
                    n = min(len(lo[0]), len(hi[0]))
                    found = ((lo[0][:n] + hi[0][:n]) / 2, (lo[1][:n] + hi[1][:n]) / 2)
            self.cache[cache_key] = found
        return self.cache[cache_key]

    def box(self, n_opts, init, argos_msg_time, m, func, ctrl, eta_target):
        """(center, half height) of the buffer box over the last PY_BUFFER_LAST_FRACTION of the steps:
        mean of the mean curve and mean of its 95% CI. None without data."""
        found = self.curve(n_opts, init, argos_msg_time, m, func, ctrl, eta_target)
        if found is None or len(found[0]) == 0:
            return None
        mean, ci = found
        n = max(1, int(np.ceil(len(mean) * PY_BUFFER_LAST_FRACTION)))
        if np.all(np.isnan(mean[-n:])):
            return None
        center = float(np.nanmean(mean[-n:]))
        half = float(np.nanmean(ci[-n:])) if np.any(~np.isnan(ci[-n:])) else 0.0
        return center, half

##################################################################################
# 4. PLOTTING
##################################################################################

def _select(df, eta, func, ctrl, m):
    if df is None or df.empty:
        return df.iloc[0:0] if df is not None else pd.DataFrame()
    mask = (np.isclose(df['eta'], eta, atol=1e-3)
            & (df['function'] == func)
            & np.isclose(df['control_par'], ctrl, atol=1e-3)
            & (df['vote_msg'] == m))
    return df[mask]

def build_panel(coh, msgs, py, n_opts, msg_time, conf, m, corrs):
    """Curves by spatial correlation and the two Python boxes of the same m (rho* and buffer),
    for the main eta and the inset eta."""
    boxes, buffers_py = py
    eta_main, eta_inset = ETAS_BY_OPTIONS[n_opts]
    panel = {}
    for which, eta in (('main', eta_main), ('inset', eta_inset)):
        a = _select(coh, eta, conf['func'], conf['ctrl'], m)
        b = _select(msgs, eta, conf['func'], conf['ctrl'], m)
        curves = {c: a[np.isclose(a['spat_corr'], c)] for c in corrs}
        buffers = {c: b[np.isclose(b['spat_corr'], c)] for c in corrs} if not b.empty else {}
        init = a['init_distr'].iloc[0] if not a.empty else np.nan
        # Python boxes of the m of the column
        box = boxes.box(n_opts, init, msg_time, m, conf['func'], conf['ctrl'], eta)
        buf = buffers_py.box(n_opts, init, msg_time, m, conf['func'], conf['ctrl'], eta)
        panel[which] = {'curves': curves, 'buffers': buffers, 'm': m,
                        'box': box if len(box) else None, 'buffer_box': buf}
    panel['empty'] = all(all(d.empty for d in panel[w]['curves'].values()) for w in ('main', 'inset'))
    return panel

def _draw_series(target_ax, part, flags):
    max_x = 0
    for corr, a_df in part['curves'].items():
        color = CORR_COLORS.get(int(corr), 'gray')
        for _, row in a_df.iterrows():
            y, ci = row['data'], row['ci95']
            n = min(len(y), len(ci))
            if n == 0:
                continue
            x = row['x'][:n]
            max_x = max(max_x, row['n_ticks'])
            target_ax.plot(x, y[:n], color=color, linestyle='-', linewidth=2)
            if np.any(~np.isnan(ci[:n])):
                target_ax.fill_between(x, y[:n] - ci[:n], y[:n] + ci[:n], facecolor=color, alpha=0.2)
            flags['corr'].add(int(corr))
    for corr, b_df in part['buffers'].items():
        color = CORR_COLORS.get(int(corr), 'gray')
        for _, row in b_df.iterrows():
            y = row['data']
            if len(y) == 0:
                continue
            max_x = max(max_x, row['n_ticks'])
            target_ax.plot(row['x'], y, color=color, linestyle=(0, (5, 5)), linewidth=2)
            flags['msgs'] = True
    return max_x

def draw_panel(ax, panel, flags, x_end):
    """One panel: ARGoS curves (black corr 0, red corr 1), Python boxes by m, inset with the second eta."""
    final_main = [row['data'][~np.isnan(row['data'])][-1]
                  for d in panel['main']['curves'].values() for _, row in d.iterrows()
                  if np.any(~np.isnan(row['data']))]
    has_inset = (any(not d.empty for d in panel['inset']['curves'].values())
                 or panel['inset']['box'] is not None or panel['inset']['buffer_box'] is not None)
    ax_in = None
    if has_inset:
        high = bool(final_main) and float(np.mean(final_main)) > 0.5
        ax_in = ax.inset_axes([0.2, 0.05, 0.45, 0.5] if high else [0.2, 0.45, 0.45, 0.5])
        ax_in.grid(alpha=0.2)

    _draw_series(ax, panel['main'], flags)
    if ax_in is not None:
        _draw_series(ax_in, panel['inset'], flags)

    # Two Python boxes after the end of the series, for the m of the column:
    # rho* on the left, buffer (hatched) on the right
    box_w = x_end * 0.05
    pos_rho, pos_buf = x_end + box_w * 1.0, x_end + box_w * 2.25
    right = x_end + box_w * 3.0
    for part, target_ax in ((panel['main'], ax), (panel['inset'], ax_in)):
        if target_ax is None:
            continue
        color = PY_BOX_COLOR
        bps = []
        if part['box'] is not None:
            bps.append((target_ax.boxplot(part['box'], positions=[pos_rho], widths=box_w, patch_artist=True,
                                          showfliers=False, manage_ticks=False), None))
            flags['py_rho'] = True
        if part['buffer_box'] is not None:
            center, half = part['buffer_box']
            stats_ = [{'med': center, 'q1': center - half, 'q3': center + half,
                       'whislo': center - half, 'whishi': center + half, 'fliers': []}]
            bps.append((target_ax.bxp(stats_, positions=[pos_buf], widths=box_w, patch_artist=True,
                                      showfliers=False, manage_ticks=False), '////'))
            flags['py_buffer'] = True
        for bp, hatch in bps:
            for patch in bp['boxes']:
                patch.set_facecolor(color)
                patch.set_alpha(0.8)
                if hatch:
                    patch.set_hatch(hatch)
            for median in bp['medians']:
                median.set_color('black')

    y_ticks = np.linspace(0, 1.0, 5)
    major = np.arange(0, x_end + 1, 9000)
    for target_ax in (ax, ax_in):
        if target_ax is None:
            continue
        target_ax.set_xlim(0, right)
        target_ax.set_ylim(-0.03, 1.03)
        target_ax.set_yticks(y_ticks)
        target_ax.set_xticks(major)
        target_ax.set_xticks(np.arange(0, x_end + 1, 3000), minor=True)
    ax.set_xticklabels([str(int(t / TICKS_PER_S)) for t in major])
    ax.grid(which='major', ls="--", alpha=0.4)
    ax.grid(which='minor', ls="--", alpha=0.4)
    if ax_in is not None:
        ax_in.tick_params(axis='both', which='both', labelbottom=False, labelleft=False,
                          bottom=True, left=True, length=2)

def _legend(fig, flags):
    handles = [Line2D([0], [0], color=CORR_COLORS[c], ls='-', lw=4, label=rf'$\rho^*$, corr. {c}')
               for c in sorted(flags['corr']) if c in CORR_COLORS]
    if flags['msgs']:
        handles.append(Line2D([0], [0], color='gray', ls='--', lw=4, label=r'$\|\mathcal{B}\|$'))
    if flags['py_rho']:
        handles.append(Patch(facecolor=PY_BOX_COLOR, edgecolor='black', label=r'agent-based $\rho^*$'))
    if flags['py_buffer']:
        handles.append(Patch(facecolor=PY_BOX_COLOR, edgecolor='black', hatch='////', label=r'agent-based $\|\mathcal{B}\|$'))
    fig.legend(handles=handles, loc='upper center', bbox_to_anchor=(0.5, 0.0), ncol=len(handles))

def _save(fig, target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(target.with_suffix(".pdf"), dpi=200, bbox_inches="tight")
    fig.savefig(target.with_suffix(".png"), dpi=200, bbox_inches="tight")
    plt.close(fig)

def plot_grid(rows, m_values, panel_of, target: Path, group_size=None):
    """Grid of panels of fixed size; rows: (label, key) pairs; a thick line every group_size rows."""
    panels = {}
    for r_idx, (_, key) in enumerate(rows):
        for c_idx, m in enumerate(m_values):
            p = panel_of(key, m)
            if not p['empty']:
                panels[r_idx, c_idx] = p
    if not panels:
        return 0
    x_end = max((row['n_ticks'] for p in panels.values() for w in ('main', 'inset')
                 for d in p[w]['curves'].values() for _, row in d.iterrows()), default=1)
    n_rows, n_cols = len(rows), len(m_values)
    fig, axes = plt.subplots(n_rows, n_cols, figsize=(PANEL_W * n_cols + 1.5, PANEL_H * n_rows + 1.2),
                             squeeze=False, sharex=True, sharey=True)
    flags = {'corr': set(), 'msgs': False, 'py_rho': False, 'py_buffer': False}
    for r_idx, (label, _) in enumerate(rows):
        for c_idx, m in enumerate(m_values):
            ax = axes[r_idx, c_idx]
            if (r_idx, c_idx) in panels:
                draw_panel(ax, panels[r_idx, c_idx], flags, x_end)
            else:
                ax.set_visible(False)
            if r_idx == 0:
                ax.set_title(rf"$m={m}$")
            if c_idx == n_cols - 1:
                ax.text(1.05, 0.5, label, transform=ax.transAxes, ha='left', va='center', rotation=270)
            if r_idx == n_rows - 1:
                ax.set_xlabel("T (s)")
            if c_idx == 0:
                ax.set_ylabel(r"$\rho^*$")
    fig.tight_layout()
    if group_size and n_rows > group_size:
        x0 = axes[0, 0].get_position().x0 - 0.03
        x1 = axes[0, -1].get_position().x1 + 0.03
        for g in range(group_size, n_rows, group_size):
            y = (axes[g - 1, 0].get_position().y0 + axes[g, 0].get_position().y1) / 2
            fig.add_artist(Line2D([x0, x1], [y, y], transform=fig.transFigure, color='black', lw=2.5))
    _legend(fig, flags)
    _save(fig, target)
    return 1

def _subset(df, n_opts, rebroadcast, corrs):
    if df.empty:
        return df
    return df[(df['n_options'] == n_opts) & (df['communication'] == rebroadcast) & df['spat_corr'].isin(corrs)]

def _figure_sets(coh, ex):
    """(options, rebroadcast) pairs and the correlations kept by the exclusions ex."""
    corrs = _kept(coh['spat_corr'].unique(), ex['spatial_correlation'])
    for n_opts in _kept(coh['n_options'].unique(), ex['options']):
        n_opts = int(n_opts)
        if n_opts not in ETAS_BY_OPTIONS:
            logging.warning(f"No eta pair for {n_opts} options: skipped")
            continue
        for rb in _kept(coh.loc[coh['n_options'] == n_opts, 'communication'].unique(), ex['rebroadcast']):
            yield n_opts, int(rb), corrs

def plot_standard(coh, msgs, py, ex, out_dir: Path) -> int:
    """One image per (options, rebroadcast, message timeout): columns m, rows the control functions."""
    count = 0
    for n_opts, rb, corrs in _figure_sets(coh, ex):
        c_sub, m_sub = _subset(coh, n_opts, rb, corrs), _subset(msgs, n_opts, rb, corrs)
        rows = [(conf['label'], conf) for conf in row_configs(c_sub, ex)]
        m_values = [int(m) for m in _kept(c_sub['vote_msg'].unique(), ex['m'])]
        for mt in _kept(c_sub['msg_exp_time'].unique(), ex['msg_timeout']):
            mt = int(mt)
            c_mt = c_sub[c_sub['msg_exp_time'] == mt]
            m_mt = m_sub[m_sub['msg_exp_time'] == mt] if not m_sub.empty else m_sub
            name = f"timeout_{mt}s" + (f"_python_mt{MSG_TIME_MAP[mt]}" if mt in MSG_TIME_MAP else "")
            target = out_dir / f"options_{n_opts}" / f"rebroadcast_{rb}" / name
            count += plot_grid(rows, m_values,
                               lambda conf, m: build_panel(c_mt, m_mt, py, n_opts, mt, conf, m, corrs),
                               target)
            logging.info(f"standard: {target}")
    return count

def plot_condensed(coh, msgs, py, ex, out_dir: Path) -> int:
    """One image per (options, rebroadcast): columns m, rows the control functions with a sub-row per timeout."""
    count = 0
    for n_opts, rb, corrs in _figure_sets(coh, ex):
        c_sub, m_sub = _subset(coh, n_opts, rb, corrs), _subset(msgs, n_opts, rb, corrs)
        m_values = [int(m) for m in _kept(c_sub['vote_msg'].unique(), ex['m'])]
        mts = [int(mt) for mt in _kept(c_sub['msg_exp_time'].unique(), ex['msg_timeout'])]
        rows = []
        for conf in row_configs(c_sub, ex):
            for mt in mts:
                py_mt = f" (mt {MSG_TIME_MAP[mt]})" if mt in MSG_TIME_MAP else ""
                rows.append((conf['label'] + f"\ntimeout {mt} s{py_mt}", (conf, mt)))

        def panel_of(key, m):
            conf, mt = key
            c_mt = c_sub[c_sub['msg_exp_time'] == mt]
            m_mt = m_sub[m_sub['msg_exp_time'] == mt] if not m_sub.empty else m_sub
            return build_panel(c_mt, m_mt, py, n_opts, mt, conf, m, corrs)

        target = out_dir / f"options_{n_opts}_rebroadcast_{rb}"
        count += plot_grid(rows, m_values, panel_of, target, group_size=len(mts))
        logging.info(f"condensed: {target}")
    return count

##################################################################################
# 5. CHECKS AND MAIN
##################################################################################

def count_configuration_overlaps(coh: pd.DataFrame, boxes: PythonBoxes) -> None:
    """Print the ARGoS panels without a matching Python setting (same m)."""
    missing = []
    total = 0
    for _, row in coh.drop_duplicates(subset=['n_options', 'init_distr', 'msg_exp_time', 'vote_msg', 'function', 'control_par', 'eta']).iterrows():
        total += 1
        values = boxes.box(int(row['n_options']), row['init_distr'], row['msg_exp_time'], int(row['vote_msg']),
                           row['function'], row['control_par'], row['eta'])
        if len(values) == 0:
            missing.append((int(row['n_options']), row['eta'], row['function'], row['control_par'], int(row['vote_msg']), row['msg_exp_time']))
    print(f"ARGoS settings: {total}, with a matching Python boxplot: {total - len(missing)}")
    for m in missing:
        print(f"  no Python data: options={m[0]} eta={m[1]} {m[2]} {m[3]} m={m[4]} timeout={m[5]}")

def count_buffer_overlaps(coh: pd.DataFrame, buffers: PythonBuffers) -> None:
    """Print how many ARGoS settings have a Python buffer curve (same m)."""
    rows = coh.drop_duplicates(subset=['n_options', 'init_distr', 'msg_exp_time', 'vote_msg', 'function', 'control_par', 'eta'])
    found = sum(buffers.curve(int(r['n_options']), r['init_distr'], r['msg_exp_time'], int(r['vote_msg']),
                              r['function'], r['control_par'], r['eta']) is not None for _, r in rows.iterrows())
    print(f"ARGoS settings: {len(rows)}, with a matching Python buffer curve: {found}")

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--python-data", default=os.path.join("..", "quorum_sensing_Best_of_N", "compressed_data"),
                        help="folder with the Python results_processed_*_residence_data.parquet and *_summary_data.parquet files")
    parser.add_argument("--config", default=DEFAULT_CONFIG,
                        help=f"JSON file with the values to leave out of each kind of image (default {DEFAULT_CONFIG})")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    cfg = load_plot_config(args.config)

    coh = load_argos_metric("cohesion", keep_row_for(cfg, "cohesion"))
    if coh.empty:
        print("No ARGoS cohesion data in proc_data/cohesion")
        return
    msgs = load_argos_metric("msgs", keep_row_for(cfg, "msgs"))

    # The Python values are read for every ARGoS setting, not only for the drawn ones:
    # changing the exclusions in the config does not read the Python files again
    settings = argos_settings("cohesion")
    etas = {e for eta in settings['eta'].dropna().unique() for e in _python_eta_candidates(float(eta))}
    controls = {f: sorted(settings.loc[settings['function'] == f, 'control_par'].dropna().unique())
                for f in settings['function'].unique()}
    # The Python m are the ARGoS m: every column has the boxes of its own m
    m_values = sorted(int(m) for m in settings['vote_msg'].dropna().unique())
    del settings
    cache = Path(os.path.abspath("")) / "proc_data" / "images" / "python_final_cache.parquet"
    py = python_final.load_final_values(args.python_data, etas, m_values, PY_QUORUM_MIN, controls, cache)
    boxes = PythonBoxes(py)
    del py
    count_configuration_overlaps(coh, boxes)
    buf_cache = Path(os.path.abspath("")) / "proc_data" / "images" / "python_buffer_cache.parquet"
    buffers = PythonBuffers(python_final.load_buffer_curves(args.python_data, etas, m_values, PY_QUORUM_MIN,
                                                            controls, buf_cache))
    count_buffer_overlaps(coh, buffers)

    images = Path(os.path.abspath("")) / "proc_data" / "images"
    total = plot_standard(coh, msgs, (boxes, buffers), cfg["standard"], images / "hybrid")
    total += plot_condensed(coh, msgs, (boxes, buffers), cfg["condensed"], images / "hybrid_condensed")
    print(f"\nExecution finished. Total images saved: {total}")

if __name__ == "__main__":
    main()
