"""Example client for delegated read-only work. No dependency on Argus or desktop UI.
The profile must be created by the operator first. This client never changes grants.
"""
import json
from pathlib import Path
import subprocess
import tempfile


class LocalAgentClient:
    def __init__(self, install_dir, profile, python_command=('py','-3.13'), *, preview=False):
        self.root=Path(install_dir).resolve()
        self.profile=profile
        self.command=[*python_command,'-I','-B',str(self.root/'launcher.py'),*(['--dev-preview'] if preview else []),'--actor','--profile',profile]

    def _call(self,*args,allowed=(0,)):
        proc=subprocess.run([*self.command,*map(str,args)],cwd=self.root,capture_output=True,encoding='utf-8',errors='replace')
        try:result=json.loads(proc.stdout)
        except ValueError as exc:raise RuntimeError('Local Agent CLI did not return JSON; check local startup-error.log') from exc
        if proc.returncode not in allowed:raise RuntimeError('Local Agent: '+str(result.get('status','failed')))
        return result

    def submit(self,task):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'task.json';path.write_text(json.dumps(task,ensure_ascii=False),encoding='utf-8')
            return self._call('submit',path)['job_id']

    def run(self,job_id):return self._call('run',job_id,allowed=(0,2,3,4))
    def status(self,job_id):return self._call('status',job_id)
    def cancel(self,job_id):return self._call('cancel',job_id)
    def result(self,job_id):return self._call('result',job_id)
    def brief(self,job_id):return self._call('brief',job_id)['markdown']


# Example (no actions on import):
# client = LocalAgentClient(r'F:\LocalAgent\Preview-0.4.1\LocalAgentApp', 'argus', preview=True)
# job = client.submit({'schema':1,'kind':'research','goal':'Исследуй HAR: маршруты API и пагинация','seconds':90})
# print(client.run(job))
# result = client.result(job)  # local data: review before sharing it with another agent
