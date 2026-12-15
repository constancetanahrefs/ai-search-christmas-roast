"""App modules. Loading .env here means every entry point (web app, `python -m applications.cli`,
scripts/*) sees the same settings without each one remembering to load it."""
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # python-dotenv not installed: rely on the real environment
    pass
