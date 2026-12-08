---
title: Add-on plugins
---

# Add-on plugins

Another QGIS plugin can add to the scenario editor without changing this one: a way to
open scenarios from a server of your own, say. QGIS loads every plugin into one Python
process, so an add-on reaches this plugin through `qgis.utils.plugins` and registers on
its `extensions` (`plugin/extensions.py`).

```python
import qgis.utils

class MyAddOn:
    def initGui(self):
        main = qgis.utils.plugins.get("spatial_orbatter")
        if main is None or main.extensions.API_VERSION < 1:
            return
        self.main = main
        self.entry = main.extensions.add_menu_entry("Open from my server…", self.open)
        main.extensions.add_request_headers(self.headers)
        main.extensions.add_remote_method("myserver.status", self.status)

    def unload(self):
        self.main.extensions.remove_menu_entry(self.entry)
        self.main.extensions.remove_request_headers(self.headers)
        self.main.extensions.remove_remote_method("myserver.status")
```

| What | Call | What it does |
|---|---|---|
| Menu entry | `extensions.add_menu_entry(text, callback, object_name="", status_tip="")` | An entry in the scenario toolbar's menu and in the plugin's own menu; returns what `remove_menu_entry` takes |
| Open a scenario | `main.scenario_editor.open_external_scenario(scenario, source, details=None)` | Opens an ORBAT Mapper scenario (a dict) in the editor and says "Opened from *source*"; `editor.opened_from` keeps `source`, `details` and the time until another scenario opens. Ask `editor.confirm_discard()` first |
| Request headers | `extensions.add_request_headers(provider)` | `provider(url)` returns the headers for a picture the editor fetches from `url`, or `None` when the URL is not the add-on's own: this is how a token reaches the add-on's server and no other |
| Remote-control method | `extensions.add_remote_method(name, handler)` | `handler(params)` joins the [remote-control API](dev-container) under the add-on's own prefix; a `ValueError` becomes the caller's error message |

QGIS may load the add-on before this plugin. When `qgis.utils.plugins` has no
`"spatial_orbatter"` yet, connect to `iface.initializationCompleted` and register then.

`extensions.API_VERSION` goes up when one of these changes in a way an add-on has to
follow. It is 1.
