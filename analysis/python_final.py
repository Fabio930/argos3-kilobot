"""Final value of every run of the agent-based (Python) model, read a piece at a time.

The residence Parquet files of the Python model hold, for every run and option,
the whole series as text: as Python strings they take many GBs. Here each file
is read one row group at a time, only the rows that can match an ARGoS panel
are kept (quorum minimum, m, eta, initialization, control function and value),
every series is cut to its last value inside Arrow, and the memory is given
back after each row group. The result is a small table, one row per run, cached in
proc_data/images/python_final_cache.parquet and rebuilt only when a Python file is
newer or the wanted settings change.

load_buffer_curves does the same for the summary Parquet files: the mean over runs of
the valid messages in the buffer of an agent and its 95% CI, normalised by n_agents - 1 (cache
proc_data/images/python_buffer_cache.parquet).
"""
import ctypes
import ctypes.util
import json
import logging
import os
from pathlib import Path

import numpy as np
import pandas as pd

COLUMNS = ['run_id', 'r_type', 'init_distr', 'n_options', 'eta', 'min_qrm_buf', 'msg_time_exp',
           'msg_per_step', 'sigmd_par', 'r_value', 'r_shape', 'option_id', 'data']
FILE_GLOB = "results_processed_*_residence_data.parquet"
SUMMARY_GLOB = "results_processed_*_summary_data.parquet"
SUMMARY_COLUMNS = ['metric', 'r_type', 'init_distr', 'n_agents', 'n_options', 'eta', 'min_qrm_buf',
                   'msg_time_exp', 'msg_per_step', 'sigmd_par', 'r_value', 'r_shape']

_LAST_TOKEN = r'(?P<v>[^,\[\]\s]*)[\s\]]*$'
_NUMBER = r'^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$'

try:  # glibc only: lets free() give memory back to the system
    _libc = ctypes.CDLL(ctypes.util.find_library("c"))
    _libc.malloc_trim
except (OSError, AttributeError, TypeError):
    _libc = None


def _last_value(cell) -> float:
    """Last value of a serialized series ("[0.1, 0.2, 0.3]" -> 0.3), NaN if there is none."""
    if not isinstance(cell, str):
        return np.nan
    tail = cell.rsplit(',', 1)[-1].strip(' []')
    try:
        return float(tail)
    except ValueError:
        clean = cell.replace('[', ' ').replace(']', ' ').replace(',', ' ').replace('None', 'nan')
        arr = np.fromstring(clean, dtype=float, sep=' ')
        return float(arr[-1]) if arr.size else np.nan


def _final_values(column) -> np.ndarray:
    """Last value of every series, computed inside Arrow; the few series not ending with a number in Python."""
    import pyarrow as pa
    import pyarrow.compute as pc
    tok = pc.struct_field(pc.extract_regex(column, _LAST_TOKEN), [0])
    is_num = pc.fill_null(pc.match_substring_regex(tok, _NUMBER), False)
    values = pc.if_else(is_num, tok, pa.scalar(None, pa.string())).cast(pa.float64())
    values = values.to_numpy(zero_copy_only=False).astype(float)
    slow = np.flatnonzero(~is_num.to_numpy(zero_copy_only=False))
    if slow.size:
        texts = pc.take(column, pa.array(slow)).to_pylist()
        values[slow] = [_last_value(t) for t in texts]
    return values


def _release_memory():
    import pyarrow as pa
    pa.default_memory_pool().release_unused()
    if _libc is not None:
        _libc.malloc_trim(0)


def _finish(chunk: pd.DataFrame) -> pd.DataFrame:
    """Initialization, control function and parameter in the names of the ARGoS data, compact types."""
    init = chunk['init_distr'].astype(str).str.strip()
    shape = chunk['r_shape'].astype(str).to_numpy()
    r_type = chunk['r_type'].astype(str).to_numpy()
    function = np.where(r_type == 'static', 'static',
                        np.where(pd.Series(shape).str.contains('poly').to_numpy(), 'polynomial',
                                 np.where(shape == 'direct', 'linear', shape)))
    control = np.where(function == 'static', chunk['r_value'].to_numpy(dtype=float),
                       np.where(function == 'polynomial', chunk['sigmd_par'].to_numpy(dtype=float), 0.0))
    out = pd.DataFrame({
        'n_options': chunk['n_options'].to_numpy(dtype=np.int16),
        'init_mode': init.str.extract(r'([A-Za-z]*)$', expand=False).fillna('').to_numpy(),
        'init_value': pd.to_numeric(init.str.replace(r'[A-Za-z]+$', '', regex=True), errors='coerce').round(3).to_numpy(),
        'msg_time_exp': chunk['msg_time_exp'].to_numpy(dtype=np.int16),
        'msg_per_step': chunk['msg_per_step'].to_numpy(dtype=np.int16),
        'function': function,
        'control_par': np.round(control, 3),
        'eta': np.round(chunk['eta'].to_numpy(dtype=float), 3),
    })
    for col, dtype in (('run_id', np.int32), ('option_id', np.int16), ('value', np.float32)):
        if col in chunk.columns:
            out[col] = chunk[col].to_numpy(dtype=dtype)
    return out


def _read_file(path: Path, etas, m_values, quorum_min, controls) -> pd.DataFrame:
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    frames = []
    eta_set = pa.array(sorted(etas), type=pa.float64())
    m_set = pa.array(sorted(m_values), type=pa.int64())
    with pq.ParquetFile(str(path)) as pf:
        cols = [c for c in COLUMNS if c in pf.schema_arrow.names]
        for g in range(pf.num_row_groups):
            table = pf.read_row_group(g, columns=cols)
            mask = pc.equal(table['min_qrm_buf'], quorum_min)
            mask = pc.and_(mask, pc.is_in(table['msg_per_step'].cast(pa.int64()), value_set=m_set))
            mask = pc.and_(mask, pc.is_in(pc.round(table['eta'], 3), value_set=eta_set))
            # Initialization 'a' (or none): the one used by the ARGoS arena
            mask = pc.and_(mask, pc.match_substring_regex(table['init_distr'].cast(pa.string()), r'^[0-9.]+a?$'))
            table = table.filter(pc.fill_null(mask, False))
            if table.num_rows:
                values = _final_values(table['data'])
                chunk = table.drop(['data']).to_pandas()
                chunk['value'] = values
                chunk = _finish(chunk)
                # Only the control functions and values of the ARGoS data
                keep = _keep_controls(chunk, controls)
                if keep.any():
                    frames.append(chunk[keep])
                del chunk
            del table
            _release_memory()
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _keep_controls(chunk: pd.DataFrame, controls: dict) -> np.ndarray:
    """Rows with a control function and value of the ARGoS data."""
    keep = np.zeros(len(chunk), dtype=bool)
    for func, ctrls in controls.items():
        keep |= (chunk['function'].to_numpy() == func) & np.isin(chunk['control_par'].to_numpy(), ctrls)
    return keep


def _cache_key(files, etas, m_values, quorum_min, controls, table) -> dict:
    return {
        "etas": sorted(round(float(e), 3) for e in etas),
        "m": sorted(int(m) for m in m_values),
        "quorum_min": int(quorum_min),
        "table": table,
        "controls": {f: sorted(round(float(v), 3) for v in vals) for f, vals in sorted(controls.items())},
        "files": {f.name: os.path.getmtime(f) for f in files},
    }


def _read_cache(cache_path: Path, key: dict):
    meta_path = cache_path.with_suffix(".json")
    if cache_path.exists() and meta_path.exists():
        try:
            if json.loads(meta_path.read_text()) == key:
                return pd.read_parquet(cache_path)
        except (OSError, ValueError):
            pass
    return None


def _write_cache(df: pd.DataFrame, cache_path: Path, key: dict):
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_name(cache_path.name + ".tmp")
    df.to_parquet(tmp, index=False)
    os.replace(tmp, cache_path)
    cache_path.with_suffix(".json").write_text(json.dumps(key))


def _pyarrow_ok(what: str) -> bool:
    try:
        import pyarrow  # noqa: F401
        return True
    except ImportError:
        logging.error(f"pyarrow is needed for the Python data (see the usage in plot_results.py): plots without {what}")
        return False


RUN_KEYS = ['n_options', 'init_mode', 'init_value', 'msg_time_exp', 'msg_per_step', 'function', 'control_par', 'eta', 'run_id']


def per_run(part: pd.DataFrame) -> pd.DataFrame:
    """One row per run: final value of option 0 ('v0') and the highest final value over the options ('vmax')."""
    part = part[part['option_id'] != -1]
    v0 = part[part['option_id'] == 0].groupby(RUN_KEYS, sort=False)['value'].last().rename('v0')
    vmax = part.groupby(RUN_KEYS, sort=False)['value'].max().rename('vmax')
    return pd.concat([v0, vmax], axis=1).reset_index()


def load_final_values(python_dir: str, etas, m_values, quorum_min: int, controls: dict, cache_path: Path) -> pd.DataFrame:
    """Final values per run (see per_run) of the Python settings that can match an ARGoS panel.

    controls: control function ('static', 'linear', 'polynomial') -> its parameter values in the ARGoS data.
    """
    files = sorted(Path(python_dir).glob(FILE_GLOB))
    if not files:
        logging.warning(f"No Python residence Parquet files in {python_dir}: plots without boxplots")
        return pd.DataFrame()
    if not _pyarrow_ok("boxplots"):
        return pd.DataFrame()
    key = _cache_key(files, etas, m_values, quorum_min, controls, "per_run")
    cached = _read_cache(cache_path, key)
    if cached is not None:
        logging.info(f"Python final values from cache {cache_path}")
        return cached

    frames = []
    for f in files:
        logging.info(f"Reading the final values of {f.name}")
        part = _read_file(f, key["etas"], key["m"], key["quorum_min"], key["controls"])
        if not part.empty:
            part = per_run(part)
        logging.info(f"  {len(part)} rows kept")
        if not part.empty:
            frames.append(part)
    if not frames:
        return pd.DataFrame()
    py = pd.concat(frames, ignore_index=True)

    _write_cache(py, cache_path, key)
    logging.info(f"Python final values: {len(py)} rows, cached in {cache_path}")
    return py


def _read_summary(path: Path, etas, m_values, quorum_min, controls) -> pd.DataFrame:
    """Buffer curves of one summary file: the small columns first, then the series a batch at a time."""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    with pq.ParquetFile(str(path)) as pf:
        names = pf.schema_arrow.names
        if 'mean' not in names or 'metric' not in names:
            return pd.DataFrame()
        table = pf.read(columns=[c for c in SUMMARY_COLUMNS if c in names])
        mask = pc.equal(table['metric'], 'buffer')
        mask = pc.and_(mask, pc.equal(table['min_qrm_buf'], quorum_min))
        mask = pc.and_(mask, pc.is_in(table['msg_per_step'].cast(pa.int64()), value_set=pa.array(sorted(m_values), type=pa.int64())))
        mask = pc.and_(mask, pc.is_in(pc.round(table['eta'], 3), value_set=pa.array(sorted(etas), type=pa.float64())))
        # Initialization 'a' (or none): the one used by the ARGoS arena
        mask = pc.and_(mask, pc.match_substring_regex(table['init_distr'].cast(pa.string()), r'^[0-9.]+a?$'))
        rows = np.flatnonzero(pc.fill_null(mask, False).to_numpy(zero_copy_only=False))
        if rows.size == 0:
            return pd.DataFrame()
        small = table.take(pa.array(rows)).drop(['metric']).to_pandas()
        del table
        info = _finish(small)
        keep = _keep_controls(info, controls)
        rows, info = rows[keep], info[keep].reset_index(drop=True)
        norm = np.maximum(1.0, small['n_agents'].to_numpy(dtype=float)[keep] - 1.0)
        del small
        if rows.size == 0:
            return pd.DataFrame()

        series = {'mean': [None] * rows.size, 'ci95': [None] * rows.size}
        columns = [c for c in series if c in names]
        start = 0
        for batch in pf.iter_batches(batch_size=2000, columns=columns):
            stop = start + batch.num_rows
            lo, hi = np.searchsorted(rows, [start, stop])
            if hi > lo:
                for name in columns:
                    col = batch.column(name)
                    for j in range(lo, hi):
                        values = col[int(rows[j] - start)].values.to_numpy(zero_copy_only=False)
                        series[name][j] = (np.asarray(values, dtype=float) / norm[j]).astype(np.float32)
            start = stop
            del batch
            _release_memory()
    info['curve'] = series['mean']
    info['ci95'] = series['ci95']
    return info


def load_buffer_curves(python_dir: str, etas, m_values, quorum_min: int, controls: dict, cache_path: Path) -> pd.DataFrame:
    """Mean buffer of an agent over time (normalised by n_agents - 1) for the Python settings that can match an ARGoS panel."""
    files = sorted(Path(python_dir).glob(SUMMARY_GLOB))
    if not files:
        logging.warning(f"No Python summary Parquet files in {python_dir}: plots without Python buffer curves")
        return pd.DataFrame()
    if not _pyarrow_ok("Python buffer curves"):
        return pd.DataFrame()
    key = _cache_key(files, etas, m_values, quorum_min, controls, "buffer_mean_ci95")
    cached = _read_cache(cache_path, key)
    if cached is not None:
        logging.info(f"Python buffer curves from cache {cache_path}")
        return cached

    frames = []
    for f in files:
        logging.info(f"Reading the buffer curves of {f.name}")
        part = _read_summary(f, key["etas"], key["m"], key["quorum_min"], key["controls"])
        logging.info(f"  {len(part)} curves kept")
        if not part.empty:
            frames.append(part)
        _release_memory()
    if not frames:
        return pd.DataFrame()
    curves = pd.concat(frames, ignore_index=True)
    _write_cache(curves, cache_path, key)
    logging.info(f"Python buffer curves: {len(curves)}, cached in {cache_path}")
    return curves
