"""Test-only deterministic loss of one post-fetch patch inventory reply."""
import sys
from pathlib import Path
sys.dont_write_bytecode = True
ROOT = next(p for p in Path(__file__).resolve().parents if (p / 'tools/simfleet.py').exists())
sys.path.insert(0, str(ROOT / 'tools'))
import simfleet
original = simfleet.SimFleet.send_patch_list
lost = False

def send_patch_list(self, device, source):
    global lost
    if device.mac == '02:53:49:4d:00:02' and 'alpha' in device.patches:
        if not lost:
            lost = True
            self.log(device, 'TEST: dropped first post-fetch /os/patches reply')
            return
        # Switch monitors also query inventories: count only a re-query
        # received while this box is still on its previous active patch.
        if device.active_patch != 'alpha':
            self.log(device, 'TEST: received another patches query for lossy box')
    return original(self, device, source)

simfleet.SimFleet.send_patch_list = send_patch_list
if __name__ == "__main__":
    simfleet.main()
