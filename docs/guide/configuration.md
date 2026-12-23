# Configuration Management

Configuration management in the framework is built around dataclasses and provides automatic JSON serialization, CRUD operations, and backup/restore functionality.

## Defining Configuration

Configuration is just a dataclass:

```python
from dataclasses import dataclass


@dataclass
class MyDeviceConfig:
    """Device configuration."""

    identifier: str
    name: str
    host: str
    port: int = 8080
    api_key: str = ""
```

The framework automatically handles:

- ✅ JSON serialization/deserialization
- ✅ Type validation
- ✅ Default values
- ✅ Nested dataclasses

## Creating a Config Manager

```python
from ucapi_framework import BaseConfigManager

config = BaseConfigManager[MyDeviceConfig](
    data_path="./config",
    add_handler=driver.on_device_added,
    remove_handler=driver.on_device_removed,
)
```

## CRUD Operations

### Add or Update

```python
device_config = MyDeviceConfig(
    identifier="device_1",
    name="My Device",
    host="192.168.1.100",
)

config.add_or_update(device_config)
```

### Get

```python
device = config.get("device_1")
if device:
    print(f"Found: {device.name}")
```

### Remove

```python
if config.remove("device_1"):
    print("Device removed")
```

### Iterate All

```python
for device in config.all():
    print(f"Device: {device.name} at {device.host}")
```

### Check Existence

```python
if config.contains("device_1"):
    print("Device exists")
```

### Clear All

```python
config.clear()  # Removes all devices
```

## Persistence

Configuration is automatically persisted to disk:

- **Auto-save** on add/update/remove
- **Auto-load** on initialization
- **Atomic writes** prevent corruption
- **Backup on changes** (optional)

`store()` serializes the complete configuration before writing, writes and fsyncs
a temporary file in the destination directory, then atomically replaces
`config.json`. Serialization and write failures leave the previous file intact.
Existing file permissions and ownership are preserved; new files follow the
process umask. Symlink-based configurations update the target and preserve the
link. Replacement requires write permission on the containing directory and a
filesystem that supports replacing the target. Existing `store()`/CRUD calls
retain an in-place write fallback, with a warning, when filesystem restrictions
prevent replacement (such as a directly bind-mounted individual file or a
writable file in a locked directory). This compatibility fallback has the original
non-atomic behavior. `commit_updates()` never uses it: mount the configuration
directory and allow replacement to use transactions safely.
Temporary files are removed after failure when the filesystem permits cleanup.

The parent directory is synced after replacement where supported. A failure of
that final directory sync is logged but does not report an already committed save
as rolled back. This is atomic replacement, not a multi-process locking mechanism.

### Transactional Updates

Use `snapshot()` and `commit_updates()` to replace credentials or other values
without changing live configuration until persistence succeeds:

```python
from dataclasses import replace

snapshot = config.snapshot()  # Independent copies, including nested data.
updates = [
    replace(entry, api_key=new_api_key)
    for entry in snapshot
    if entry.identifier in affected_device_ids
]
if not updates or not config.commit_updates(updates):
    raise OSError("Could not save replacement credentials")
```

`commit_updates()` updates existing IDs only. It applies your
`update_device_fields()` hook to independent staged copies and saves all changes
in one file replacement. Unknown or duplicate IDs, invalid data, and write failures
return `False` without changing live entries or the previous saved file. An empty
update is a successful no-op. On success, only updated entries are replaced;
unaffected entries retain their object identity. Inputs are copied, so later
mutation of the caller's replacements cannot change the committed entries.

Add/remove callbacks do not run for these updates. After success, refresh running
devices' references to the changed configuration or arrange reconnection. Custom
`update_device_fields()` hooks must only modify the supplied staged entry; external
side effects cannot be rolled back. These synchronous calls do not coordinate
concurrent writer processes or make arbitrary integration storage transactional.

Existing `get()`, `all()`, `update()`, and callback semantics remain unchanged.
`get()` returns a shallow dataclass copy; `all()` exposes live entries. Use
`snapshot()` before changing nested lists or dictionaries. Legacy `update()` still
mutates the original entry in place, even if saving fails; callers requiring
rollback should adopt `commit_updates()`.

Custom managers overriding `store()` must implement the new
`_store_snapshot(devices)` hook or override `commit_updates()` before opting into
transactions. Otherwise `commit_updates()` raises `NotImplementedError` to avoid
bypassing custom serialization/storage. `_store_snapshot()` must write its
candidate atomically without publishing it, changing live configuration, or
invoking callbacks; return `True` only after committing and preserve previous
saved data on failure. Base `store()` uses the same hook. Existing custom
`store()` implementations continue to work for existing CRUD calls.

## Backup & Restore

### Export Configuration

```python
json_backup = config.get_backup_json()
# Save to file or send to user
```

### Import Configuration

```python
success = config.restore_from_backup_json(json_backup)
if success:
    print("Configuration restored")
```

## Configuration Callbacks

The config manager can notify your driver when devices are added or removed:

```python
def on_device_added(device_config: MyDeviceConfig) -> None:
    """Called when device is added."""
    print(f"Device added: {device_config.name}")
    driver.add_configured_device(device_config)


def on_device_removed(device_config: MyDeviceConfig | None) -> None:
    """Called when device is removed."""
    if device_config is None:
        print("All devices removed")
        driver.clear_devices()
    else:
        print(f"Device removed: {device_config.name}")
        driver.remove_device(driver.get_device_id(device_config))


config = BaseConfigManager[MyDeviceConfig](
    data_path="./config",
    add_handler=on_device_added,
    remove_handler=on_device_removed,
)
```

## Dynamic Configuration Updates

Devices can update their own configuration at runtime:

```python
class MyDevice(StatelessHTTPDevice):
    async def authenticate(self) -> None:
        """Authenticate and update token."""
        new_token = await self._get_auth_token()
        
        # Update config with new token
        self.update_config(api_token=new_token)
        # Changes are automatically persisted!
```

## Type Safety

The config manager is fully typed:

```python
config = BaseConfigManager[MyDeviceConfig](...)

# IDE knows this returns MyDeviceConfig | None
device = config.get("device_1")

# Type checking works
if device:
    print(device.host)  # ✅ IDE autocomplete works
    print(device.invalid)  # ❌ Type error
```

## Migration Support

The framework supports configuration migration:

```python
class MyConfigManager(BaseConfigManager[MyDeviceConfig]):
    def migration_required(self) -> bool:
        """Check if migration is needed."""
        # Check for old config format
        return os.path.exists("old_config.json")
    
    async def migrate(self) -> bool:
        """Migrate from old format."""
        # Load old config
        with open("old_config.json") as f:
            old_data = json.load(f)
        
        # Convert to new format
        for item in old_data:
            new_config = MyDeviceConfig(
                identifier=item["id"],
                name=item["device_name"],
                host=item["ip"],
            )
            self.add_or_update(new_config)
        
        # Clean up old file
        os.remove("old_config.json")
        return True
```

## Best Practices

1. **Use dataclasses** - They're simple, type-safe, and work great with the framework
2. **Provide defaults** - Use default values for optional fields
3. **Keep it flat** - Avoid deep nesting when possible
4. **Use type hints** - Full type safety means fewer bugs
5. **Validate on load** - Use `__post_init__` for validation if needed

```python
@dataclass
class MyDeviceConfig:
    identifier: str
    name: str
    host: str
    port: int = 8080
    
    def __post_init__(self):
        """Validate configuration."""
        if not 1 <= self.port <= 65535:
            raise ValueError(f"Invalid port: {self.port}")
        
        # Normalize host
        self.host = self.host.strip()
```

See the [API Reference](../api/config.md) for complete documentation.
