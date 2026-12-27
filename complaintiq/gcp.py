"""GCS immutable batches, generation-checked state and BigQuery batch ingestion."""

import base64
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
import hashlib
from io import BytesIO
import json
import os
import re
from uuid import uuid4

from .warehouse import (
    CHANNELS, CLUSTERING, FIRST_DAY, PRODUCTS, SCHEMA, STATES, TARGET_SCHEMA, VERSION,
    CloudConfig, InDoubtError, Prepared, WarehouseError, json_bytes, parse_date,
)

PARTITION_START = f"DATE '{FIRST_DAY.isoformat()}'"


@dataclass(frozen=True)
class Checkpoint:
    initial: date
    through: date | None
    generation: int = 0


def table_ddl(table_id: str) -> str:
    columns = ",\n  ".join(f"{name} {kind}" + (" NOT NULL" if mode == "REQUIRED" else "")
                           for name, kind, mode in TARGET_SCHEMA)
    return (f"CREATE TABLE IF NOT EXISTS `{table_id}` (\n  {columns}\n)\n"
            f"PARTITION BY date_received\nCLUSTER BY {', '.join(CLUSTERING)}\n"
            "OPTIONS (require_partition_filter = TRUE);")


def quality_sql(table_id: str, *, partitioned: bool) -> str:
    partition_filter = f"WHERE date_received >= {PARTITION_START}" if partitioned else ""
    return f"""
SELECT COUNT(*) AS rows, COUNT(DISTINCT complaint_id) AS unique_ids,
  COUNTIF(NOT REGEXP_CONTAINS(complaint_id, r'^[1-9][0-9]{{0,18}}$')
    OR date_received < {PARTITION_START} OR product NOT IN UNNEST(@products)
    OR (state IS NOT NULL AND state NOT IN UNNEST(@states))
    OR (submission_channel IS NOT NULL AND submission_channel NOT IN UNNEST(@channels))) AS invalid
FROM `{table_id}`
{partition_filter}
"""


def merge_sql(target: str, stage: str) -> str:
    values = [name for name, _, _ in SCHEMA]
    fields = [name for name, _, _ in TARGET_SCHEMA]
    payload = ", ".join([*(f"S.{name}" for name in values),
                         "@source_kind", "@observed_at", "@batch_sha256"])
    updates = [*(f"{name} = S.{name}" for name in values if name != "complaint_id"),
               "source_kind = @source_kind", "observed_at = @observed_at",
               "batch_sha256 = @batch_sha256"]
    return f"""
MERGE `{target}` T USING `{stage}` S
ON T.complaint_id = S.complaint_id AND T.date_received >= {PARTITION_START}
WHEN MATCHED AND (
  (@source_kind = 'api' AND T.source_kind = 'archive')
  OR (T.source_kind = @source_kind AND @observed_at >= T.observed_at
      AND T.batch_sha256 != @batch_sha256)
) THEN UPDATE SET {', '.join(updates)}
WHEN NOT MATCHED THEN INSERT ({', '.join(fields)}) VALUES ({payload})
"""


class GCP:
    def __init__(self, config, storage_client, warehouse_client, bigquery, errors, crc32c):
        self.cfg = config
        self.storage = storage_client
        self.raw = storage_client.bucket(config.raw_bucket)
        self.state = storage_client.bucket(config.state_bucket)
        self.bq = warehouse_client
        self.sdk = bigquery
        self.errors = errors
        self.crc32c = crc32c
        self.scope = f"complaintiq/{config.table_id}"

    @classmethod
    def connect(cls, config: CloudConfig):
        if os.environ.get("GOOGLE_APPLICATION_CREDENTIALS"):
            raise WarehouseError("Unset GOOGLE_APPLICATION_CREDENTIALS and use user or attached identity ADC")
        try:
            import google.auth
            from google.api_core import exceptions
            from google.cloud import bigquery, storage
            from google.oauth2 import service_account
            import google_crc32c
        except ImportError as error:
            raise WarehouseError("Install requirements-gcp.txt for cloud commands") from error
        credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        if isinstance(credentials, service_account.Credentials):
            raise WarehouseError("Service-account key credentials are not supported")
        return cls(config, storage.Client(project=config.project, credentials=credentials),
                   bigquery.Client(project=config.project, location=config.location, credentials=credentials),
                   bigquery, exceptions, google_crc32c.value)

    def check_locations(self):
        dataset = self.bq.get_dataset(f"{self.cfg.project}.{self.cfg.dataset}")
        for name, resource in (("dataset", dataset), ("raw bucket", self.raw), ("state bucket", self.state)):
            if name != "dataset":
                resource.reload()
            if resource.location.lower() != self.cfg.location.lower():
                raise WarehouseError(f"{name} must be in {self.cfg.location}")

    @contextmanager
    def lock(self):
        run_id = f"ciq_{uuid4().hex}"
        lock = self.state.blob(f"{self.scope}/writer.json")
        try:
            lock.upload_from_string(json_bytes({
                "run_id": run_id, "project": self.cfg.project, "location": self.cfg.location,
                "created_at": datetime.now(UTC).isoformat(),
            }), content_type="application/json", if_generation_match=0, checksum="crc32c")
        except self.errors.PreconditionFailed:
            raise WarehouseError("The warehouse writer is locked; check the existing run") from None
        generation = int(lock.generation)
        safe_to_unlock = True
        try:
            yield run_id
        except (InDoubtError, KeyboardInterrupt, SystemExit):
            safe_to_unlock = False
            raise
        finally:
            if safe_to_unlock:
                lock.delete(if_generation_match=generation)

    def checkpoint(self, initial: date) -> Checkpoint:
        blob = self.state.blob(f"{self.scope}/api-checkpoint.json")
        try:
            blob.reload()
        except self.errors.NotFound:
            return Checkpoint(initial, None)
        try:
            generation = int(blob.generation)
            document = json.loads(blob.download_as_bytes(if_generation_match=generation, checksum="crc32c"))
            previous_initial = parse_date(document["initial"])
            through = parse_date(document["through"])
            if (
                document["schema"] != VERSION or document["table"] != self.cfg.table_id
                or previous_initial != initial or through < initial
                or not re.fullmatch(r"[a-f0-9]{64}", document["batch_sha256"])
                or not re.fullmatch(r"ciq_[a-f0-9]{32}", document["run_id"])
                or generation <= 0
            ):
                raise ValueError
        except (KeyError, ValueError, TypeError):
            raise WarehouseError("Checkpoint is invalid or belongs to a different source scope") from None
        return Checkpoint(initial, through, generation)

    def advance(self, checkpoint: Checkpoint, through: date, sha256: str, run_id: str):
        if through < checkpoint.initial or (checkpoint.through and through <= checkpoint.through):
            raise WarehouseError("Checkpoint must move forward")
        blob = self.state.blob(f"{self.scope}/api-checkpoint.json")
        blob.upload_from_string(json_bytes({
            "schema": VERSION, "table": self.cfg.table_id, "initial": checkpoint.initial.isoformat(),
            "through": through.isoformat(), "batch_sha256": sha256, "run_id": run_id,
        }), content_type="application/json", if_generation_match=checkpoint.generation, checksum="crc32c")

    def upload(self, prepared: Prepared) -> list[str]:
        uris = []
        for index, batch in enumerate(prepared.batches):
            payload = batch.path.read_bytes()
            if hashlib.sha256(payload).hexdigest() != batch.sha256:
                raise WarehouseError("Local batch checksum mismatch")
            checksum = base64.b64encode(self.crc32c(payload).to_bytes(4, "big")).decode("ascii")
            name = f"{self.scope}/{VERSION}/{prepared.sha256}/{index:06d}-{batch.sha256}.ndjson"
            expected = {"sha256": batch.sha256, "schema": VERSION, "rows": str(batch.rows),
                        "provenance": json_bytes(prepared.provenance).decode("ascii")}
            blob = self.raw.blob(name)
            blob.metadata = expected
            try:
                blob.upload_from_file(BytesIO(payload), size=len(payload), if_generation_match=0,
                                      content_type="application/x-ndjson", checksum="crc32c")
            except self.errors.PreconditionFailed:
                # A previous attempt may have created the immutable object.
                pass
            blob.reload()
            if (blob.metadata != expected or blob.size != len(payload) or blob.crc32c != checksum
                    or blob.content_type != "application/x-ndjson"):
                raise WarehouseError("Existing GCS batch checksum or provenance differs")
            uris.append(f"gs://{self.cfg.raw_bucket}/{name}")
        return uris

    def _schema(self):
        return [self.sdk.SchemaField(name, kind, mode=mode) for name, kind, mode in SCHEMA]

    @staticmethod
    def _schema_matches(table, fields):
        aliases = {"BOOL": "BOOLEAN"}
        return [(f.name, aliases.get(f.field_type, f.field_type), f.mode)
                for f in table.schema] == list(fields)

    def check_target(self):
        table = self.bq.get_table(self.cfg.table_id)
        partitioning = table.time_partitioning
        if (
            not self._schema_matches(table, TARGET_SCHEMA) or partitioning is None
            or partitioning.field != "date_received" or partitioning.type_ != "DAY"
            or not table.require_partition_filter or list(table.clustering_fields or ()) != list(CLUSTERING)
        ):
            raise WarehouseError("Target schema, partitioning or clustering differs from the warehouse contract")

    def _job(self, submit, job_id, *, collect=True):
        try:
            job = submit()
        except (self.errors.BadRequest, self.errors.Forbidden):
            raise
        except Exception:
            try:
                job = self.bq.get_job(job_id, location=self.cfg.location)
            except Exception as error:
                raise InDoubtError(f"Cannot establish the state of BigQuery job {job_id}") from error
        try:
            result = job.result(timeout=300)
            rows = list(result) if collect else []
        except Exception as error:
            try:
                job.reload()
            except Exception:
                raise InDoubtError(f"Cannot establish the state of BigQuery job {job_id}") from error
            if job.state == "DONE" and job.error_result:
                raise WarehouseError(f"BigQuery job {job_id} failed") from error
            raise InDoubtError(f"BigQuery result unavailable for job {job_id}") from error
        if job.error_result:
            raise WarehouseError(f"BigQuery job {job_id} failed")
        return job, rows

    def _query(self, sql, job_id, params=()):
        config = self.sdk.QueryJobConfig(
            use_legacy_sql=False, maximum_bytes_billed=self.cfg.maximum_bytes_billed,
            query_parameters=list(params),
        )
        return self._job(lambda: self.bq.query(
            sql, job_config=config, job_id=job_id, location=self.cfg.location, job_retry=None,
        ), job_id)[1]

    def _quality(self, table_id, job_id, *, partitioned):
        params = [self.sdk.ArrayQueryParameter(name, "STRING", values) for name, values in (
            ("products", sorted(set(PRODUCTS.values()) | {"OTHER"})),
            ("states", sorted(STATES)), ("channels", sorted(set(CHANNELS.values()) | {"OTHER"})),
        )]
        row, = self._query(quality_sql(table_id, partitioned=partitioned), job_id, params)
        result = {name: row[name] for name in ("rows", "unique_ids", "invalid")}
        if result["rows"] != result["unique_ids"] or result["invalid"]:
            raise WarehouseError("BigQuery quality checks found invalid or duplicate records")
        return result

    def quality(self):
        self.check_target()
        return self._quality(self.cfg.table_id, f"ciq_quality_{uuid4().hex}", partitioned=True)

    def ingest(self, prepared: Prepared, run_id: str):
        self.check_target()
        if not prepared.rows:
            return
        if prepared.rows != sum(batch.rows for batch in prepared.batches):
            raise WarehouseError("Prepared batch counts do not reconcile")
        uris = self.upload(prepared)
        stage_id = f"{self.cfg.project}.{self.cfg.dataset}._stage_{run_id}"
        stage = self.sdk.Table(stage_id, schema=self._schema())
        stage.expires = datetime.now(UTC) + timedelta(days=1)
        self.bq.create_table(stage)
        config = self.sdk.LoadJobConfig(
            schema=self._schema(), source_format="NEWLINE_DELIMITED_JSON", create_disposition="CREATE_NEVER",
            write_disposition="WRITE_EMPTY", ignore_unknown_values=False, max_bad_records=0, autodetect=False,
        )
        job_id = f"{run_id}_load"
        job, _ = self._job(lambda: self.bq.load_table_from_uri(
            uris, stage_id, job_config=config, job_id=job_id, location=self.cfg.location,
        ), job_id, collect=False)
        if (job.output_rows != prepared.rows or job.errors
                or not self._schema_matches(self.bq.get_table(stage_id), SCHEMA)):
            raise WarehouseError("BigQuery load was partial or its schema differs")
        stage_quality = self._quality(stage_id, f"{run_id}_stage_quality", partitioned=False)
        if stage_quality["rows"] != prepared.rows:
            raise WarehouseError("Staging row count differs from the source")
        duplicate, = self._query(f"""
SELECT COUNT(*) AS duplicates FROM (
  SELECT T.complaint_id FROM `{self.cfg.table_id}` T
  JOIN `{stage_id}` S ON T.complaint_id = S.complaint_id
  WHERE T.date_received >= {PARTITION_START}
  GROUP BY T.complaint_id HAVING COUNT(*) > 1
)
""", f"{run_id}_target_quality")
        if duplicate["duplicates"]:
            raise WarehouseError("The target contains duplicate IDs for this batch")
        observed_at = (datetime.now(UTC) if prepared.provenance["kind"] == "api" else
                       datetime.fromisoformat(prepared.provenance["downloaded_at"]))
        params = [self.sdk.ScalarQueryParameter(*spec) for spec in (
            ("source_kind", "STRING", prepared.provenance["kind"]),
            ("observed_at", "TIMESTAMP", observed_at), ("batch_sha256", "STRING", prepared.sha256),
        )]
        self._query(merge_sql(self.cfg.table_id, stage_id), f"{run_id}_merge", params)
