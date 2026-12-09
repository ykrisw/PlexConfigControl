"""Installer storage gate: discover Plex before inspecting/creating output folders."""
from dataclasses import dataclass
from pathlib import Path
from .plex_storage import PlexStorage, StorageDiscoveryError, discover_plex_storage
from .naming import Naming
from .storage import Destination, inspect_destination, create_destination, reuse_destination, RenameRequired


@dataclass(frozen=True)
class InstallationStoragePlan:
    parent: str
    plex: PlexStorage
    naming: Naming = Naming()
    existing: Destination | None = None


def plan_storage(api, parent, *, manual_source=None, folder_name=None, archive_prefix=None, reuse_existing=False):
    naming=Naming.from_input(folder_name,archive_prefix)
    plex=discover_plex_storage(api,manual_source=manual_source)
    # Current emergency rollback operates on a whole dataset. Never silently
    # include unrelated data when Host Path points to a shared-dataset folder.
    if not plex.dedicated_dataset_root:
        raise StorageDiscoveryError('DEDICATED_PLEX_DATASET_REQUIRED')
    parent=str(Path(parent))
    inspected=inspect_destination(parent,folder_name=naming.folder_name,forbidden_paths=(plex.source,'/mnt/TrueNAS/TrueNAS/PBS-Data'))
    existing=None
    if inspected.get('status')=='RENAME_REQUIRED':
        if not reuse_existing:
            raise RenameRequired('Rename the existing selected backup directory before continuing')
        existing=reuse_destination(parent,folder_name=naming.folder_name,
                                   forbidden_paths=(plex.source,'/mnt/TrueNAS/TrueNAS/PBS-Data'))
    return InstallationStoragePlan(parent,plex,naming,existing)


def create_storage(api, plan):
    if not isinstance(plan,InstallationStoragePlan):
        raise StorageDiscoveryError('INSTALLATION_STORAGE_PLAN_REQUIRED')
    # Read again immediately before the exclusive create. Discovery is not an
    # enduring grant of authority; the worker must recheck before each operation.
    if discover_plex_storage(api,manual_source=plan.plex.source if plan.plex.storage_type=='manual' else None)!=plan.plex:
        raise StorageDiscoveryError('PLEX_STORAGE_CHANGED')
    options={'folder_name':plan.naming.folder_name,
             'forbidden_paths':(plan.plex.source,'/mnt/TrueNAS/TrueNAS/PBS-Data')}
    if plan.existing is not None:
        current=reuse_destination(plan.parent,**options)
        if current!=plan.existing:
            raise StorageDiscoveryError('ARCHIVE_DESTINATION_CHANGED')
        return current
    return create_destination(plan.parent,**options)


def manual_path_prompt(error, language='en'):
    """Installer form model; a failed auto-detection never removes manual entry."""
    if not isinstance(error,StorageDiscoveryError):
        raise TypeError('Expected a storage discovery failure')
    pl=language=='pl'
    return {
        'code':error.code,
        'manual_entry_available':True,
        'field':'manual_plex_config_path',
        'label':'Ścieżka konfiguracji Plex' if pl else 'Plex configuration path',
        'message':('Nie udało się potwierdzić lokalizacji konfiguracji Plex. Wpisz ścieżkę ręcznie i ponów sprawdzenie.' if pl else
                   'Plex configuration storage could not be confirmed. Enter its path manually and check again.'),
        'submit_label':'Sprawdź ścieżkę' if pl else 'Check path',
        'verification_required':True,
    }
