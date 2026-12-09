import {operationProgress,progressDescription} from './operation-workspace.mjs';
import {normalizeOutcome} from './operation-outcome.mjs';
const polish={
  'Regular archive file required':'Archiwum musi być zwykłym plikiem.',
  'Archive must be a regular file':'Archiwum musi być zwykłym plikiem.',
  'Too many entries':'Archiwum zawiera zbyt wiele wpisów.',
  'Unsafe or duplicate path':'Archiwum zawiera niedozwoloną lub powtórzoną ścieżkę.',
  'Links and special files unsupported':'Archiwum zawiera nieobsługiwane dowiązania lub pliki specjalne.',
  'Size limit exceeded':'Przekroczono dozwolony rozmiar zawartości archiwum.',
  'Incomplete file':'Plik wewnątrz archiwum jest niekompletny.',
  'Required Plex files missing':'Brak wymaganych plików konfiguracji Plex.',
  'Stream limit exceeded':'Przekroczono limit rozpakowanego strumienia gzip.',
  'Corrupt or unreadable archive':'Archiwum jest uszkodzone lub nie można go odczytać.',
  'Archive changed during validation':'Archiwum zmieniło się podczas weryfikacji.',
  'Archive is unavailable or unreadable':'Archiwum jest niedostępne lub nie można go odczytać.',
  'Archive location is not configured':'Lokalizacja archiwów nie została skonfigurowana.',
  'Archive location is unavailable':'Lokalizacja archiwów jest niedostępna.',
  'Another operation or recovery must finish':'Najpierw zakończ poprzednią operację lub odzyskiwanie.',
  'Another operation is running':'Trwa inna operacja.',
  'Choose a recognized backup archive':'Wybierz archiwum o obsługiwanej nazwie kopii zapasowej.',
  'Application restarted before validation completed':'Aplikacja uruchomiła się ponownie przed zakończeniem weryfikacji.',
  'Validation could not be started':'Nie udało się rozpocząć weryfikacji.',
  'Sign in required':'Zaloguj się ponownie.',
  'Restore confirmation changed. Refresh and confirm again.':'Potwierdzenie przywracania jest nieaktualne. Odśwież i potwierdź ponownie.',
};

export function restoreError(message,language='en'){
  if(!message)return '';
  return language==='pl'?(polish[message]||`Nie udało się wykonać żądania. Szczegóły: ${message}`):String(message);
}

export function restorePresentation(state,language='en'){
  const pl=language==='pl',tx=(en,polish)=>pl?polish:en;
  const operation=state.snapshot?.operation?.operation,phase=operation?.phase;
  const restore=operation?.kind==='RESTORE';
  const unresolved=state.snapshot?.operation?.publication?.pending===true;
  const executing=restore&&normalizeOutcome(operation.outcome)?.code==='RESTORE_IN_PROGRESS';
  const admitted=state.submission?.blocked===true||['QUEUED','RUNNING','RECOVERY_REQUIRED'].includes(state.snapshot?.operation?.execution?.state);
  const waiting=!admitted&&!executing&&!unresolved&&restore&&['WAITING_FOR_PLEX_STOP','READY'].includes(phase);
  const active=admitted||executing||unresolved||['VALIDATING','RUNNING','RECOVERY_REQUIRED'].includes(phase);
  const details=restore?operation.validation_details:null;
  let notice=restoreError(state.error,language);
  if(!notice&&['FAILED','INTERRUPTED'].includes(details?.status))notice=restoreError(details.reason,language);
  if(!notice&&executing&&!['ROLLING_BACK','CONFIRMING_RESTORE'].includes(state.snapshot?.operation?.progress?.stage))notice=tx('Start Plex manually after Restore.','Po przywróceniu uruchom Plex ręcznie.');
  if(!notice&&(unresolved||phase==='RECOVERY_REQUIRED'))notice=tx('Recovery or cleanup must be completed before continuing.','Przed kontynuowaniem trzeba zakończyć odzyskiwanie lub sprzątanie.');
  const readiness=state.snapshot?.readiness;
  if(!notice&&waiting){
    const qnap=readiness?.platform==='QNAP';
    if(readiness?.reason==='QNAP_AUTHENTICATION_REQUIRED')notice=tx('Sign in to QNAP on Dashboard.','Zaloguj się do QNAP na Pulpicie.');
    const reasons={
      STOP_PLEX_MANUALLY:qnap
        ?tx('Archive and databases verified. Stop Plex manually in QNAP App Center.','Archiwum i bazy zweryfikowane. Zatrzymaj Plex ręcznie w QNAP App Center.')
        :tx('Archive validated. Stop Plex manually in TrueNAS Apps. This panel will wait.','Archiwum zweryfikowane. Zatrzymaj Plex ręcznie w TrueNAS Apps. Panel będzie czekał.'),
      QNAP_AUTHENTICATION_REQUIRED:notice,
      PLEX_STOP_NOT_CONFIRMED:tx('Plex is not confirmed stopped. Restore remains blocked.','Nie potwierdzono zatrzymania Plex. Przywracanie pozostaje zablokowane.'),
      ARCHIVE_CHANGED_REVALIDATE:tx('The archive changed. Cancel preparation, then validate it again.','Archiwum zmieniło się. Anuluj przygotowanie, a następnie zweryfikuj je ponownie.'),
      RECOVERY_REQUIRED:tx('Recovery or cleanup is required.','Wymagane jest odzyskiwanie lub sprzątanie.'),
      VALIDATE_ARCHIVE_FIRST:tx('Validate the selected archive before continuing.','Przed kontynuowaniem zweryfikuj wybrane archiwum.'),
    };
    notice=readiness?.ready===true&&readiness.plex?.state==='STOPPED'&&readiness.plex?.available!==false?
      state.snapshot?.capabilities?.restore_execute===true?
        tx('Archive validated and Plex is stopped. Confirm the selected archive to restore.','Archiwum zweryfikowane i Plex zatrzymany. Potwierdź wybrane archiwum, aby je przywrócić.'):
        tx('Archive validated and Plex is stopped. Restore execution is disabled in this installation.','Archiwum zweryfikowane i Plex zatrzymany. Wykonywanie przywracania jest wyłączone w tej instalacji.'):
      reasons[readiness?.reason]||tx('Checking Restore readiness…','Sprawdzanie gotowości przywracania…');
  }
  const progress=operationProgress(state.snapshot?.operation,'RESTORE');
  let progressLabel='';
  if(restore&&phase==='VALIDATING'&&progress){
    const stages={STAGING_ARCHIVE:tx('Preparing a temporary copy','Przygotowywanie kopii tymczasowej'),
      VERIFYING_RESTORE:tx('Comparing the extracted files','Porównywanie rozpakowanych plików'),
      FINALIZING_VALIDATION:tx('Finishing archive verification…','Kończenie weryfikacji archiwum…'),
      READING_ARCHIVE:tx('Reading archive files','Odczyt plików archiwum'),CHECKING_GZIP:tx('Checking gzip stream','Sprawdzanie strumienia gzip'),HASHING_ARCHIVE:tx('Calculating archive checksum','Obliczanie sumy kontrolnej archiwum')};
    progressLabel=stages[progress.stage]||tx('Archive validation','Weryfikacja archiwum');
  }
  if(executing&&progress?.operation==='RESTORE'&&progress.active===true){
    const stages={CONFIRMING_RESTORE:tx('Removing the previous configuration','Usuwanie poprzedniej konfiguracji'),
      PREPARING:tx('Preparing Restore','Przygotowanie przywracania'),
      STAGING_ARCHIVE:tx('Copying the archive to temporary storage','Kopiowanie archiwum do katalogu tymczasowego'),
      CREATING_SNAPSHOT:tx('Creating emergency snapshot','Tworzenie migawki awaryjnej'),
      RESTORING:tx('Restoring configuration','Przywracanie konfiguracji'),
      VERIFYING_RESTORE:tx('Verifying restored configuration','Weryfikacja przywróconej konfiguracji'),
      ROLLING_BACK:tx('Recovering previous configuration','Odzyskiwanie poprzedniej konfiguracji'),
      REMOVING_SNAPSHOT:tx('Removing emergency snapshot','Usuwanie migawki awaryjnej')};
    progressLabel=stages[progress.stage]||tx('Finishing Restore…','Kończenie przywracania…');
  }
  return {notice,progressLabel,progressText:progressLabel ? progressDescription(progressLabel,progress,language) : '',waiting,active,
    validateDisabled:state.snapshot?.capabilities?.archive_validation===false||!state.selected||state.busy||!operation||waiting||active,
    cancelVisible:waiting,cancelDisabled:state.busy,selectionDisabled:state.busy||waiting||active||!operation};
}
