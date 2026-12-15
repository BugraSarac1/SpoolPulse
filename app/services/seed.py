"""İlk açılış örnek verileri ve temizleme."""
from __future__ import annotations

import random
from datetime import timedelta
from pathlib import Path
from typing import Dict, Optional

from sqlalchemy.orm import Session

from app.models import AmsSlot, JobFilament, PrintJob, Spool, utcnow
from app.services import energy, settings_service
from app.services.threemf_builder import render_plate_png
from app.services.threemf_parser import save_thumbnail

SAMPLE_SPOOLS = [
    dict(brand="Elegoo", material="PLA", color_name="Siyah", color_hex="#161616", remaining_g=1000, price_per_kg=749),
    dict(brand="Sunlu", material="PETG", color_name="Siyah", color_hex="#1C1C1C", remaining_g=850, price_per_kg=799),
    dict(brand="Elegoo", material="PLA", color_name="Beyaz", color_hex="#F5F5F5", remaining_g=620, price_per_kg=749),
    dict(brand="eSun", material="PLA", color_name="Turuncu", color_hex="#FF6A13", remaining_g=400, price_per_kg=829),
    dict(brand="Polymaker", material="PLA", color_name="Mavi", color_hex="#1E5AC8", remaining_g=120, price_per_kg=899),
]

SAMPLE_JOBS = [
    "Kablo Düzenleyici", "Telefon Standı", "Saksı v3", "3DBenchy", "Kulaklık Askısı",
    "Masa Organizeri", "Dişli Seti", "Raspberry Pi Kutusu", "Anahtarlık", "Duvar Kancası",
    "Lamba Abajuru", "Kalemlik", "Drone Gövdesi", "Fan Kanalı",
]


def seed_if_needed(session: Session, thumbnails_dir: Path) -> bool:
    if settings_service.get_value(session, "seeded"):
        return False
    spools = []
    for data in SAMPLE_SPOOLS:
        sp = Spool(
            initial_weight_g=1000.0,
            spool_weight_g=200.0,
            critical_threshold_g=150.0,
            status="active",
            is_sample=True,
            notes="Örnek veri",
            **data,
        )
        session.add(sp)
        spools.append(sp)
    session.flush()

    eff_price, eff_power = 3.0, 120.0
    rng = random.Random(42)
    now = utcnow()
    thumb_cache = {}
    for i, name in enumerate(SAMPLE_JOBS):
        days_ago = rng.randint(2, 160)
        dur = rng.randint(30, 420) * 60
        finished = now - timedelta(days=days_ago, hours=rng.randint(0, 12))
        failed = i in (3, 9)
        progress = 100.0 if not failed else float(rng.choice([22, 40, 63]))
        used_spools = rng.sample(spools[:4], 2 if i % 4 == 0 else 1)
        job = PrintJob(
            name=name,
            file_name=f"{name}.gcode.3mf",
            source="sample",
            status="failed" if failed else "finished",
            progress=progress,
            started_at=finished - timedelta(seconds=dur),
            finished_at=finished,
            estimated_s=dur,
            duration_s=int(dur * progress / 100),
            is_sample=True,
        )
        job.electricity_cost = round(job.duration_s / 3600 * eff_power / 1000 * eff_price, 2)
        key = tuple(sp.color_hex for sp in used_spools)
        if key not in thumb_cache:
            thumb_cache[key] = save_thumbnail(render_plate_png(list(key)), thumbnails_dir)
        job.thumbnail = thumb_cache[key]
        for idx, sp in enumerate(used_spools, start=1):
            planned = round(rng.uniform(10, 140), 2)
            used = round(planned * progress / 100, 2)
            job.filaments.append(
                JobFilament(
                    filament_index=idx,
                    material=sp.material,
                    color_hex=sp.color_hex,
                    planned_g=planned,
                    planned_m=round(planned / 2.98, 2),
                    used_g=used,
                    used_m=round(used / 2.98, 2),
                    spool_id=sp.id,
                    spool_label=sp.label,
                    deducted_g=0.0,  # geçmiş veri: makara ağırlıkları zaten güncel
                    cost=round(used / 1000 * sp.price_per_kg, 2),
                    ams_slot=f"A{idx}",
                )
            )
        session.add(job)
    settings_service.set_value(session, "seeded", "1")
    session.flush()
    return True


def reprice_samples(session: Session, old_currency: str, new_currency: str,
                    overrides: Optional[Dict[str, float]] = None) -> int:
    """Örnek veriler TL fiyatlarıyla oluşturulur. Para birimi seçilince/değişince yalnızca ÖRNEK makara ve
    baskıların tutarları yaklaşık çevrilir (oran: iki para biriminin referans kWh tarifesi). Kullanıcının
    gerçek verilerine dokunulmaz: kur bilinmediği için gerçek tutarlar asla dönüştürülmez."""
    old = energy.reference_tariff(old_currency or "TRY", overrides)
    new = energy.reference_tariff(new_currency, overrides)
    if not old or not new or old == new:
        return 0
    factor = new / old
    n = 0
    for sp in session.query(Spool).filter(Spool.is_sample.is_(True)).all():
        sp.price_per_kg = round((sp.price_per_kg or 0.0) * factor, 2)
        n += 1
    for job in session.query(PrintJob).filter(PrintJob.is_sample.is_(True)).all():
        job.electricity_cost = round((job.electricity_cost or 0.0) * factor, 2)
        for f in job.filaments:
            f.cost = round((f.cost or 0.0) * factor, 2)
        n += 1
    session.flush()
    return n


def clear_sample_data(session: Session) -> dict:
    jobs = session.query(PrintJob).filter(
        (PrintJob.is_sample.is_(True)) | (PrintJob.source.in_(["sample", "simulation"]))
    ).all()
    n_jobs = len(jobs)
    for j in jobs:
        session.delete(j)
    session.flush()
    sample_ids = [sp.id for sp in session.query(Spool).filter(Spool.is_sample.is_(True)).all()]
    for slot in session.query(AmsSlot).all():
        session.delete(slot)
    n_spools = 0
    if sample_ids:
        session.query(JobFilament).filter(JobFilament.spool_id.in_(sample_ids)).update(
            {JobFilament.spool_id: None, JobFilament.deducted_g: 0.0}, synchronize_session=False
        )
        n_spools = session.query(Spool).filter(Spool.id.in_(sample_ids)).delete(synchronize_session=False)
    settings_service.set_value(session, "seeded", "cleared")
    session.flush()
    return {"deleted_jobs": n_jobs, "deleted_spools": n_spools}
