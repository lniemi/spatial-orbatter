# Tests

The pytest suite covers the symbol engine and its cache. The scenario editor is checked
end to end by `dev/remote/smoke.py` against a running QGIS, not from here.

```bash
dev/remote/test.sh                 # this suite in a fresh qgis/qgis container, as CI runs it
dev/remote/test.sh -k cache        # arguments go to pytest
dev/remote/matrix.sh               # the suite and the smoke run on every supported QGIS
dev/windows/run.sh                 # the same on Windows, in the virtual machine
```

`conftest.py` gives the tests a QGIS application and a throwaway symbol cache; the
settings are in `pyproject.toml`. The documentation's *Working on the plugin* page
describes the whole setup.
