import os
import importlib
import pkgutil
from app.db.session import Base
from .prescription import Prescription
from .prescription_settings import PrescriptionSettings
from .patient_vital import PatientVital
from .patient_caregiver_access import PatientCaregiverAccess
from .fallguard import (FallGuardQuestion, FallGuardAssessment, FallGuardAnswer, FallGuardConsent, FallGuardRedFlagEvent,
                        FallGuardDraft, FallGuardCarerAlert, FallGuardAuditLog, FallGuardOverride)

# Automatically import all models in this directory
models_dir = os.path.dirname(__file__)
for module_info in pkgutil.iter_modules([models_dir]):
    module_name = module_info.name
    importlib.import_module(f"app.db.models.{module_name}")