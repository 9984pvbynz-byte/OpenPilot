"""Versioned SQLite storage containing configuration and credential references only."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import re
import sqlite3
from threading import RLock
from typing import Any

from pydantic import ValidationError

from .contracts import ChannelConfig, MODEL_ROLES, TASK_TYPE_PATTERN, ModelProviderError, RoutingConfig, credential_reference

SCHEMA_VERSION = 1
MAX_CHANNELS = 256
MAX_TASK_ROUTES = 256


def default_data_path() -> Path:
    if os.name == "nt":
        root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return root / "OpenPilot" / "model-providers.sqlite3"


class ModelStore:
    """Open lazily; serialize transactions and use foreign keys across connections."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self.lock = RLock()
        self._connection: sqlite3.Connection | None = None
        self._closed = False

    def _connect(self) -> sqlite3.Connection:
        if self._closed:
            raise ModelProviderError("STORAGE_CLOSED", "Model configuration storage is closed.")
        if self._connection is not None:
            return self._connection
        connection = None
        try:
            if self.path != ":memory:":
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.path, timeout=5, isolation_level=None, check_same_thread=False)
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("CREATE TABLE IF NOT EXISTS schema_metadata (name TEXT PRIMARY KEY, value INTEGER NOT NULL)")
            version = connection.execute("SELECT value FROM schema_metadata WHERE name='schema_version'").fetchone()
            if version is not None and version[0] != SCHEMA_VERSION:
                raise ModelProviderError("SCHEMA_VERSION_UNSUPPORTED", "The model configuration schema version is unsupported.")
            connection.execute("CREATE TABLE IF NOT EXISTS model_channels (id TEXT PRIMARY KEY, document TEXT NOT NULL)")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS model_routes (kind TEXT NOT NULL CHECK(kind IN ('default','role','task_type')), "
                "route_key TEXT NOT NULL, channel_id TEXT NOT NULL REFERENCES model_channels(id) ON DELETE RESTRICT, "
                "PRIMARY KEY(kind,route_key))"
            )
            if version is None:
                connection.execute("INSERT INTO schema_metadata(name,value) VALUES ('schema_version',?)", (SCHEMA_VERSION,))
            connection.execute("COMMIT")
            self._connection = connection
            return connection
        except ModelProviderError:
            if connection is not None:
                connection.close()
            raise
        except (sqlite3.Error, OSError):
            if connection is not None:
                connection.close()
            raise ModelProviderError("STORAGE_UNAVAILABLE", "Model configuration storage could not be opened.") from None

    @contextmanager
    def _transaction(self):
        with self.lock:
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
                connection.execute("COMMIT")
            except ModelProviderError:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            except sqlite3.Error:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise ModelProviderError("STORAGE_UNAVAILABLE", "The model configuration transaction could not be completed.") from None
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    @staticmethod
    def _decode(row) -> ChannelConfig:
        try:
            channel = ChannelConfig.model_validate_json(row[1])
            if channel.id != row[0]:
                raise ValueError()
            return channel
        except (ValidationError, ValueError, TypeError):
            raise ModelProviderError("STORAGE_CORRUPT", "A stored model configuration is invalid.") from None

    def _get(self, connection, channel_id: str) -> ChannelConfig:
        row = connection.execute("SELECT id,document FROM model_channels WHERE id=?", (channel_id,)).fetchone()
        if row is None:
            raise ModelProviderError("CHANNEL_NOT_FOUND", "The model channel does not exist.")
        return self._decode(row)

    def get_channel(self, channel_id: str) -> ChannelConfig:
        with self._transaction() as connection:
            return self._get(connection, channel_id)

    def list_channels(self) -> list[ChannelConfig]:
        with self._transaction() as connection:
            return [self._decode(row) for row in connection.execute("SELECT id,document FROM model_channels ORDER BY rowid")]

    def create_channel(self, channel: ChannelConfig) -> ChannelConfig:
        with self._transaction() as connection:
            if connection.execute("SELECT COUNT(*) FROM model_channels").fetchone()[0] >= MAX_CHANNELS:
                raise ModelProviderError("CHANNEL_LIMIT_REACHED", "The configured channel limit has been reached.")
            if connection.execute("SELECT 1 FROM model_channels WHERE id=?", (channel.id,)).fetchone():
                raise ModelProviderError("CHANNEL_EXISTS", "A model channel with this ID already exists.")
            connection.execute("INSERT INTO model_channels(id,document) VALUES (?,?)", (channel.id, channel.model_dump_json()))
            return channel

    def update_channel(self, channel_id: str, changes: dict[str, Any], *, expected_binding: tuple[str, str, str | None] | None = None) -> ChannelConfig:
        if set(changes) - {"provider_id", "model_id", "display_name", "base_url", "model_capabilities", "context_window", "enabled", "api_key_reference"}:
            raise ModelProviderError("INVALID_CONFIGURATION", "Immutable or unknown channel fields cannot be changed.")
        with self._transaction() as connection:
            current = self._get(connection, channel_id)
            if expected_binding is not None and (current.provider_id, current.base_url, current.api_key_reference) != expected_binding:
                raise ModelProviderError("CREDENTIAL_REBIND_BLOCKED", "The channel endpoint or credential changed concurrently; the credential operation was rolled back.")
            if current.api_key_reference is not None and any(
                key in changes and changes[key] != getattr(current, key) for key in ("provider_id", "base_url")
            ):
                raise ModelProviderError("CREDENTIAL_REBIND_BLOCKED", "Remove the channel credential before changing its provider or endpoint.")
            values = current.model_dump()
            values.update(changes)
            # A task pins this revision. Same-tick edits and clock rollback
            # must invalidate old selections even if the model ID is unchanged.
            values["updated_at"] = max(datetime.now(UTC), current.updated_at + timedelta(microseconds=1))
            try:
                updated = ChannelConfig.model_validate(values)
            except ValidationError:
                raise ModelProviderError("INVALID_CONFIGURATION", "The model channel configuration is invalid.") from None
            connection.execute("UPDATE model_channels SET document=? WHERE id=?", (updated.model_dump_json(), channel_id))
            return updated

    def set_key_reference(self, channel_id: str, reference: str | None, *, expected_binding: tuple[str, str, str | None] | None = None) -> ChannelConfig:
        if reference is not None:
            credential_reference(reference)
        return self.update_channel(channel_id, {"api_key_reference": reference}, expected_binding=expected_binding)

    def assert_deletable(self, channel_id: str) -> ChannelConfig:
        with self._transaction() as connection:
            current = self._get(connection, channel_id)
            if connection.execute("SELECT 1 FROM model_routes WHERE channel_id=? LIMIT 1", (channel_id,)).fetchone():
                raise ModelProviderError("CHANNEL_IN_USE", "Remove all default, role and task routes before deleting this channel.")
            return current

    def delete_channel(self, channel_id: str) -> None:
        with self._transaction() as connection:
            self._get(connection, channel_id)
            if connection.execute("SELECT 1 FROM model_routes WHERE channel_id=? LIMIT 1", (channel_id,)).fetchone():
                raise ModelProviderError("CHANNEL_IN_USE", "Remove all default, role and task routes before deleting this channel.")
            connection.execute("DELETE FROM model_channels WHERE id=?", (channel_id,))

    @staticmethod
    def _routing(connection) -> RoutingConfig:
        default, roles, tasks = None, {}, {}
        for kind, key, channel_id in connection.execute("SELECT kind,route_key,channel_id FROM model_routes"):
            if kind == "default":
                default = channel_id
            elif kind == "role":
                roles[key] = channel_id
            else:
                tasks[key] = channel_id
        return RoutingConfig(default_channel_id=default, roles=roles, task_types=tasks)

    def get_routing(self) -> RoutingConfig:
        with self._transaction() as connection:
            return self._routing(connection)

    def assign_route(self, kind: str, key: str, channel_id: str | None) -> RoutingConfig:
        if kind not in ("default", "role", "task_type") or kind == "default" and key != "" or kind == "role" and key not in MODEL_ROLES:
            raise ModelProviderError("INVALID_ROUTING", "The routing assignment is invalid.")
        if kind == "task_type" and (not isinstance(key, str) or not re.fullmatch(TASK_TYPE_PATTERN, key)):
            raise ModelProviderError("INVALID_ROUTING", "The task type must be a bounded non-empty name.")
        with self._transaction() as connection:
            if channel_id is None:
                connection.execute("DELETE FROM model_routes WHERE kind=? AND route_key=?", (kind, key))
            else:
                channel = self._get(connection, channel_id)
                if not channel.enabled:
                    raise ModelProviderError("CHANNEL_DISABLED", "The selected model channel is disabled.")
                if kind == "task_type" and not connection.execute("SELECT 1 FROM model_routes WHERE kind=? AND route_key=?", (kind, key)).fetchone():
                    if connection.execute("SELECT COUNT(*) FROM model_routes WHERE kind='task_type'").fetchone()[0] >= MAX_TASK_ROUTES:
                        raise ModelProviderError("ROUTING_LIMIT_REACHED", "The task routing limit has been reached.")
                connection.execute("INSERT INTO model_routes(kind,route_key,channel_id) VALUES (?,?,?) ON CONFLICT(kind,route_key) DO UPDATE SET channel_id=excluded.channel_id", (kind, key, channel_id))
            return self._routing(connection)

    def close(self) -> None:
        with self.lock:
            self._closed = True
            if self._connection is not None:
                self._connection.close()
                self._connection = None
