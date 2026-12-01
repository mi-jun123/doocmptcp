"""Controllers invoke this only after local collection/report generation."""
from pathlib import Path
from .export_csv import after_collect
from .sources import read
from .store import atomic_text
import json

def record_collection(path,kind,run_id,receipt_dir=None):
    path=Path(path)
    status=read(path/'collection.json',{})
    if isinstance(status,dict) and any(v.get('alive') for v in status.get('live_states',{}).values()):
        result={'status':'DEFERRED_LIVE_TASKS','run_id':run_id,'reason':'Run final collect after all workers exit'}
        print('CSV records deferred: tasks still running; original partial collection retained.',flush=True)
    else:
        try:result=after_collect(path,kind,run_id)
        except Exception as e:
            if receipt_dir:atomic_text(Path(receipt_dir)/'csv_export_error.json',json.dumps({'error':str(e),'raw_collection_retained':True},ensure_ascii=False,indent=2))
            raise RuntimeError('CSV export failed after raw collection; original logs retained: '+str(e)) from e
    if receipt_dir:atomic_text(Path(receipt_dir)/'csv_export.json',json.dumps(result,ensure_ascii=False,indent=2))
    return result
