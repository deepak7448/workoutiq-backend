"""What one seed run did, per table, for the console."""

from collections import defaultdict
from dataclasses import dataclass, field


class SeedError(Exception):
    """The files have problems; nothing was written. Each problem names its file and id."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__(f"{len(problems)} problem(s) in the seed files")
        self.problems = problems


@dataclass
class Counts:
    inserted: int = 0
    updated: int = 0
    removed: int = 0


@dataclass
class Report:
    tables: defaultdict[str, Counts] = field(default_factory=lambda: defaultdict(Counts))
    # Rows an admin edited or deleted (`admin_edited_at` set): the seed leaves them alone.
    kept_admin_edits: list[str] = field(default_factory=list)
    # Rows in the database that the files no longer have; the seed never deletes catalogue rows.
    not_in_files: dict[str, list[str]] = field(default_factory=dict)
    catalog_version: int | None = None

    def count(self, table: str, *, inserted: int = 0, updated: int = 0, removed: int = 0) -> None:
        counts = self.tables[table]
        counts.inserted += inserted
        counts.updated += updated
        counts.removed += removed

    @property
    def total(self) -> Counts:
        return Counts(
            inserted=sum(c.inserted for c in self.tables.values()),
            updated=sum(c.updated for c in self.tables.values()),
            removed=sum(c.removed for c in self.tables.values()),
        )

    @property
    def changed(self) -> bool:
        total = self.total
        return bool(total.inserted or total.updated or total.removed)

    def lines(self) -> list[str]:
        lines = [
            f"  {table}: {c.inserted} inserted, {c.updated} updated, {c.removed} removed"
            for table, c in sorted(self.tables.items())
            if c.inserted or c.updated or c.removed
        ]
        if self.kept_admin_edits:
            lines.append(f"  kept admin edit: {', '.join(self.kept_admin_edits)}")
        for table, keys in sorted(self.not_in_files.items()):
            lines.append(f"  in the database but not in the files (kept): {table}: {', '.join(keys)}")
        total = self.total
        lines.append(f"{total.inserted} inserted, {total.updated} updated, {total.removed} removed")
        if self.catalog_version is not None:
            lines.append(f"catalog_version is now {self.catalog_version}")
        return lines
