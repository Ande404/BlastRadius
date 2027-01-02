"""Run the whole pipeline: python -m pipeline.run

The notebooks run the same stages and explain them.
"""
import time

from pipeline import enrich, graph, ingest, score
from utils.config import DATA, USE_SAMPLE, commit_window, get_spark


def main():
    began = time.monotonic()

    def say(message):
        print(f'{time.monotonic() - began:5.0f}s  {message}', flush=True)

    say('{} packages, activity from {} to {}, data in {}'.format(
        '10,000' if USE_SAMPLE else 'All', *commit_window(), DATA))
    ingest.run(say)
    spark = get_spark('BlastRadius')
    try:
        graph.run(spark, say)
        score.run(spark, say)
    finally:
        spark.stop()
    enrich.run(say)
    say('Done')


if __name__ == '__main__':
    main()
