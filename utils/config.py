"""Shared settings for every notebook: paths, secrets, date window, Spark session.

Everything runs locally. Nothing here depends on Colab or Google Drive.
"""
import json
import os
import subprocess
import sys
import warnings
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / '.env')

# ---------------------------------------------------------------- run settings
# USE_SAMPLE=true  -> 10k packages, fast, use this while developing
# USE_SAMPLE=false -> the whole npm-high-impact list (about 23k), the final run
USE_SAMPLE = os.getenv('USE_SAMPLE', 'true').strip().lower() in ('1', 'true', 'yes')
SAMPLE_SIZE = 10_000

# The list of packages to study. Pinned, so a rerun studies the same ones.
NPM_HIGH_IMPACT_VERSION = '1.14.0'   # 23,003 packages, published 2026-12-07

# Activity is measured over the last 12 complete months. To repeat an older run, set its last
# month in .env, for example COMMIT_WINDOW_LAST_MONTH=2026-12.
def commit_window(today=None):
    """First and last day of the window, as 'YYYY-MM-DD' text."""
    fixed = os.getenv('COMMIT_WINDOW_LAST_MONTH')
    if fixed:
        year, month = map(int, fixed.split('-'))
        next_month = date(year + month // 12, month % 12 + 1, 1)
    else:
        next_month = (today or datetime.now(timezone.utc).date()).replace(day=1)
    return str(next_month.replace(year=next_month.year - 1)), str(next_month - timedelta(days=1))

# ----------------------------------------------------------------------- paths
DATA = Path(os.getenv('BLAST_RADIUS_DATA') or ROOT / 'data')
RAW, PROCESSED, SAMPLE = DATA / 'raw', DATA / 'processed', DATA / 'sample'
FIGURES = DATA / 'figures'
for _d in (RAW, PROCESSED, SAMPLE, FIGURES):
    _d.mkdir(parents=True, exist_ok=True)


def stage_path(name, sample=None):
    """Path of a table that has both a 10k and a full version.

    Sample and full runs never share a file, so one cannot overwrite the other.
    """
    sample = USE_SAMPLE if sample is None else sample
    return str(SAMPLE / f'{name}_10k.parquet' if sample else PROCESSED / f'{name}.parquet')


def shared_path(name):
    """Path of a table that is the same for sample and full runs."""
    return str(PROCESSED / f'{name}.parquet')


def month_path(filename):
    """Path of a download that belongs to one month, such as data/raw/2026-12/npm_records.jsonl.

    A new month starts with an empty folder, so old answers are never mixed with new ones.
    """
    folder = RAW / commit_window()[1][:7]
    folder.mkdir(exist_ok=True)
    return folder / filename


SNAPSHOT_FILE = DATA / 'snapshot.json'


def load_snapshot():
    """Dates the data describes. Ages are measured from these, not from today,
    so rerunning the analysis next month on the same data gives the same scores."""
    return json.loads(SNAPSHOT_FILE.read_text())


# --------------------------------------------------------------------- secrets
def get_secret(key):
    value = os.getenv(key)
    if not value:
        raise EnvironmentError(
            f"'{key}' is not set. Copy .env.example to {ROOT / '.env'} and fill it in.")
    return value


def get_github_token():
    """GITHUB_TOKEN from .env, or the login of the GitHub CLI. Only used to read public data."""
    token = os.getenv('GITHUB_TOKEN')
    if not token:
        try:
            token = subprocess.run(['gh', 'auth', 'token'], capture_output=True, text=True).stdout.strip()
        except OSError:
            pass
    if not token:
        raise EnvironmentError('No GitHub login found. Run "gh auth login", or set GITHUB_TOKEN in .env.')
    return token


# ----------------------------------------------------------------------- Spark
SPARK_JAVA_VERSIONS = ('17', '21', '25')   # what Spark 4.3 supports


def _java_major(home):
    try:
        out = subprocess.run([str(Path(home) / 'bin/java'), '-version'],
                             capture_output=True, text=True).stderr
        return out.split('"')[1].split('.')[0]
    except (OSError, IndexError):
        return None


def find_java():
    """Return a JAVA_HOME that Spark supports, preferring the one already set."""
    candidates = [os.getenv('JAVA_HOME')]
    for version in SPARK_JAVA_VERSIONS:
        candidates += [f'/opt/homebrew/opt/openjdk@{version}', f'/usr/local/opt/openjdk@{version}',
                       f'/usr/lib/jvm/java-{version}-openjdk-amd64']
    for home in candidates:
        if home and _java_major(home) in SPARK_JAVA_VERSIONS:
            return home
    raise EnvironmentError('Spark needs Java 17, 21 or 25. On a Mac: brew install openjdk@21')


def get_spark(app_name, memory=None):
    os.environ['JAVA_HOME'] = find_java()
    os.environ['PYSPARK_PYTHON'] = sys.executable        # workers use this same venv
    os.environ['SPARK_LOCAL_IP'] = '127.0.0.1'
    # UDFs run in separate worker processes, which must also be able to import utils/
    if str(ROOT) not in os.environ.get('PYTHONPATH', '').split(os.pathsep):
        os.environ['PYTHONPATH'] = os.pathsep.join(
            filter(None, [str(ROOT), os.environ.get('PYTHONPATH')]))
    # PySpark 4.3 warns about pandas 3 on every conversion. Our results are checked in the tests.
    warnings.filterwarnings('ignore', message='PySpark does not yet fully support pandas')
    from pyspark.sql import SparkSession
    spark = (
        SparkSession.builder
        .appName(app_name)
        .master('local[*]')                              # one JVM, one thread per core
        # Only listen on this machine: no firewall popup, nothing exposed to the network
        .config('spark.driver.host', '127.0.0.1')
        .config('spark.driver.bindAddress', '127.0.0.1')
        .config('spark.driver.memory', memory or os.getenv('SPARK_MEMORY', '6g'))
        # The default of 200 is for clusters. On one laptop it just creates tiny tasks.
        .config('spark.sql.shuffle.partitions', '16')
        .config('spark.sql.session.timeZone', 'UTC')
        .config('spark.ui.showConsoleProgress', 'false')
        # GraphFrames is a JVM library: Spark downloads this JAR on first use
        .config('spark.jars.packages', 'io.graphframes:graphframes-spark4_2.13:0.12.3')
        .getOrCreate()
    )
    spark.sparkContext.setLogLevel('ERROR')
    return spark
