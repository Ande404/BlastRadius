"""Help for the notebooks: show the code of a pipeline function next to its explanation."""
import inspect

from IPython.display import Code, display


def show_code(*functions):
    display(Code('\n\n'.join(inspect.getsource(f) for f in functions), language='python'))
