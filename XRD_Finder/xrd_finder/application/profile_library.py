"""Reusable instruments for the shared record editor. Only OK edits the project."""
from dataclasses import replace
import json
import os
from pathlib import Path
from uuid import uuid4

from xrd_finder.instrument.library import InstrumentProfileLibrary, PACKAGED_PROFILE_IDS
from xrd_finder.instrument.models import InstrumentProfile, SCHEMA_VERSION
from xrd_finder.instrument.presets import packaged_instrument_profiles
from xrd_finder.instrument.profile_io import (
    _validate_profile, _validate_required_fields, export_instrument_profile, load_instrument_profile,
)
from xrd_finder.services.cache_paths import APP_DATA_ENV, default_instrument_profile_library_path
from .instruments import edited_profile, records


def unpack_snapshot(snapshot):
    """Keep apply, undo and replay independent of later changes to the library."""
    try:
        raw = json.loads(snapshot)
        if raw.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("Unsupported instrument profile schema.")
        _validate_required_fields(raw)
        profile = InstrumentProfile.from_dict(raw)
        _validate_profile(profile)
        return profile
    except (AttributeError, KeyError, TypeError, OverflowError) as exc:
        raise ValueError("Invalid instrument profile values.") from exc


class ProfileLibrary:
    def __init__(self, form, current, profile, tr):
        self.form, self.current, self.tr = form, current, tr
        self.path = (default_instrument_profile_library_path() if os.environ.get(APP_DATA_ENV)
                     else profile.directory("data") / "settings" / "instrument_profiles.json")
        self.base = current
        self._values = form.values(0)
        self._profiles = {}
        self.names()

    def _read(self):
        try:
            return InstrumentProfileLibrary(self.path, restore=False)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
            raise ValueError(self.tr("Cannot read the instrument library. The file was left unchanged.")) from exc

    def names(self):
        try:
            profiles = self._read().list_profiles()
        except (OSError, ValueError):
            # A damaged user file must not prevent editing the project or exporting a copy.
            profiles = packaged_instrument_profiles()
        self._profiles = {p.identity.name: p for p in profiles}
        return tuple(self._profiles)

    def baseline(self):
        return dict(self._values)

    def selection(self):
        if self.base is self.current:
            return {}
        return {"profile_snapshot": json.dumps(self.base.to_dict(), allow_nan=False, separators=(",", ":"))}

    def _select(self, profile):
        row = {"name": profile.identity.name, "metadata": {"instrument": profile.to_dict()}}
        self._values = self.form.field_values(records(row)[0]["values"])
        self.base = profile
        return self.baseline()

    def load(self, name):
        if name is None:
            return self._select(self.current)
        if name not in self._profiles:
            raise ValueError(self.tr("Instrument profile is no longer available."))
        return self._select(self._profiles[name])

    def new(self):
        default = InstrumentProfile.default_cu_kalpha()
        return self._select(replace(default, profile_id=f"instrument-{uuid4()}",
                                    identity=replace(default.identity, name=self.tr("New profile"))))

    def _draft(self, values):
        profile = edited_profile(self.base, self.form.edits(0, values))
        _validate_profile(profile)
        return profile

    def _add(self, profile):
        saved = self._read().add_imported_profile(profile)
        self.names()
        return saved.identity.name

    def save(self, values):
        return self._add(self._draft(values))

    def import_file(self, path):
        return self._add(load_instrument_profile(path))

    def export_file(self, path, values):
        if Path(path).resolve() == self.path.resolve():
            raise ValueError(self.tr("Choose a different file for export."))
        export_instrument_profile(self._draft(values), path)

    def can_delete(self, name):
        return name in self._profiles and self._profiles[name].profile_id not in PACKAGED_PROFILE_IDS

    def delete(self, name):
        if not self.can_delete(name):
            raise ValueError(self.tr("Only saved user profiles can be deleted."))
        profile = self._profiles[name]
        library = self._read()
        if library.get(profile.profile_id) != profile:
            raise ValueError(self.tr("Instrument profile is no longer available."))
        library.delete(profile.profile_id)
        self.names()
