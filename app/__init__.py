from importlib.metadata import version

# Read once at start-up: this is the running version, even after a "git pull"
# that has not been followed by a restart.
__version__ = version("azubi-werkbank")
