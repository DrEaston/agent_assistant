"""Safe, repeatable imports of Zepp/Amazfit SPORT and minute heart-rate CSVs."""

import bisect
import csv
import hashlib
import io
import re
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from . import shoes
from .activity_history import ActivityHistory, activity_fingerprint

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_EXTRACTED_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_FILES = 100
MAX_COMPRESSION_RATIO = 100
RECOGNIZED = frozenset(("SPORT", "HEARTRATE_AUTO", "ACTIVITY_STAGE", "ACTIVITY", "SLEEP",
                        "SLEEP_MINUTE", "BODY", "USER", "HEARTRATE", "HEALTH_DATA"))
ARIZONA = timezone(timedelta(hours=-7))


class ZeppImportError(ValueError):
    pass


def _table_name(filename):
    stem = PurePosixPath(str(filename or "").replace("\\", "/")).stem.upper()
    return next((name for name in sorted(RECOGNIZED, key=len, reverse=True)
                 if re.search(rf"(?:^|_){re.escape(name)}(?:_\d+)?$", stem)), None)


def unpack_uploads(files):
    """Return recognized CSV bytes. Inputs are (filename, bytes); archive paths are never written."""
    tables = {}
    total_upload = sum(len(data) for _, data in files)
    if not files or total_upload > MAX_UPLOAD_BYTES:
        raise ZeppImportError("Choose Zepp CSV files or a password-free zip no larger than 25 MB.")
    for filename, data in files:
        if str(filename).lower().endswith(".zip"):
            try:
                archive = zipfile.ZipFile(io.BytesIO(data))
            except (zipfile.BadZipFile, OSError):
                raise ZeppImportError("That zip could not be read. Upload a password-free Zepp export.")
            infos = archive.infolist()
            if len(infos) > MAX_ARCHIVE_FILES:
                raise ZeppImportError("That zip contains too many files.")
            extracted = 0
            for info in infos:
                path = PurePosixPath(info.filename.replace("\\", "/"))
                if info.flag_bits & 1:
                    raise ZeppImportError("Encrypted zips are not supported. Remove the password and try again.")
                if path.is_absolute() or ".." in path.parts:
                    raise ZeppImportError("That zip contains an unsafe file path.")
                extracted += info.file_size
                if extracted > MAX_EXTRACTED_BYTES or (info.file_size > max(1, info.compress_size) * MAX_COMPRESSION_RATIO):
                    raise ZeppImportError("That zip expands beyond the safe import limit.")
                table = _table_name(info.filename)
                if table and not info.is_dir():
                    tables[table] = archive.read(info)
        else:
            table = _table_name(filename)
            if table:
                tables[table] = data
    if "SPORT" not in tables:
        raise ZeppImportError("No SPORT CSV was found in those files.")
    return tables


def _rows(data, table):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ZeppImportError(f"{table} is not a UTF-8 CSV file.")
    return csv.DictReader(io.StringIO(text))


def _timestamp(value):
    parsed = datetime.strptime(str(value or "").strip(), "%Y-%m-%d %H:%M:%S%z")
    return parsed.astimezone(timezone.utc)


class ZeppImporter:
    def __init__(self, db):
        self.db = db
        self.history = ActivityHistory(db)

    def import_files(self, user_id, files):
        tables = unpack_uploads(files)
        fingerprint = hashlib.sha256(b"\0".join(
            name.encode() + b"\0" + hashlib.sha256(tables[name]).digest() for name in sorted(tables)
        )).hexdigest()
        heart_rates, hr_skipped = self._heart_rates(tables.get("HEARTRATE_AUTO"))
        accepted = skipped = 0
        reasons = {}
        for row in _rows(tables["SPORT"], "SPORT"):
            try:
                if int(row.get("type", -1)) != 1:
                    continue
                started = _timestamp(row.get("startTime"))
                elapsed = float(row.get("sportTime(s)"))
                distance = float(row.get("distance(m)"))
                if elapsed <= 0 or distance < 0:
                    raise ValueError("invalid duration or distance")
                avg_hr, max_hr = self._aggregate_hr(heart_rates, started, elapsed)
                external_id = activity_fingerprint("Run", started, distance, elapsed)
                self.db.add_trainer_imported_workout(
                    external_id=external_id, user_id=user_id, source="zepp", activity_type="Run",
                    workout_category="run", title="Zepp run", started_at=started.isoformat(),
                    distance_meters=distance, moving_time_seconds=elapsed, elapsed_time_seconds=elapsed,
                    average_heartrate=avg_hr, max_heartrate=max_hr,
                )
                conn = self.db.connect()
                workout = conn.execute(
                    "SELECT id FROM trainer_imported_workouts WHERE user_id=? AND source='zepp' AND external_id=?",
                    (user_id, external_id),
                ).fetchone()
                shoes.assign_import(self.db, user_id, "zepp", external_id)
                self.history.upsert_activity(
                    user_id, "zepp", "Run", started, external_id=external_id, distance_m=distance,
                    elapsed_s=elapsed, imported_workout_id=workout["id"],
                    provenance={"table": "SPORT", "heart_rate": bool(avg_hr)},
                )
                accepted += 1
            except (TypeError, ValueError, OverflowError):
                skipped += 1
                reasons["malformed SPORT row"] = reasons.get("malformed SPORT row", 0) + 1
        skipped += hr_skipped
        if hr_skipped:
            reasons["malformed HEARTRATE_AUTO row"] = hr_skipped
        recognized_only = sorted(set(tables) - {"SPORT", "HEARTRATE_AUTO"})
        summary = "; ".join(f"{count} {reason}" for reason, count in sorted(reasons.items()))
        conn = self.history._conn()
        conn.execute(
            """INSERT INTO tr_activity_import_jobs
               (user_id, source, fingerprint, state, accepted_count, skipped_count, error_summary)
               VALUES (?, 'zepp', ?, 'complete', ?, ?, ?)
               ON CONFLICT(user_id, source, fingerprint) DO UPDATE SET state='complete',
                 accepted_count=excluded.accepted_count, skipped_count=excluded.skipped_count,
                 error_summary=excluded.error_summary, updated_at=CURRENT_TIMESTAMP""",
            (user_id, fingerprint, accepted, skipped, summary),
        )
        self.db._commit()
        return {"accepted": accepted, "skipped": skipped, "reasons": reasons,
                "recognized_not_imported": recognized_only, "fingerprint": fingerprint}

    @staticmethod
    def _heart_rates(data):
        if not data:
            return [], 0
        samples, skipped = [], 0
        for row in _rows(data, "HEARTRATE_AUTO"):
            try:
                raw = f"{row.get('date')} {row.get('time')}"
                try:
                    when = datetime.strptime(raw, "%Y-%m-%d %H:%M")
                except ValueError:
                    when = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
                when = when.replace(tzinfo=ARIZONA).astimezone(timezone.utc)
                rate = int(row.get("heartRate"))
                if not 20 <= rate <= 260:
                    raise ValueError
                samples.append((when, rate))
            except (TypeError, ValueError):
                skipped += 1
        samples.sort()
        return ([sample[0] for sample in samples], [sample[1] for sample in samples]), skipped

    @staticmethod
    def _aggregate_hr(samples, started, elapsed):
        if not samples:
            return None, None
        times, all_rates = samples
        left = bisect.bisect_left(times, started)
        right = bisect.bisect_right(times, started + timedelta(seconds=elapsed))
        rates = all_rates[left:right]
        return (round(sum(rates) / len(rates), 1), max(rates)) if rates else (None, None)

