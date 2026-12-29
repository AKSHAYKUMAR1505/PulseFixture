import tempfile
import unittest
from pathlib import Path
import re
from fastapi.testclient import TestClient
from pulsefixture.api import create_app

class DashboardIntegration(unittest.TestCase):
    def test_dashboard_entry_and_local_api(self):
        dist=Path(__file__).resolve().parents[1]/"dashboard"/"dist"
        self.assertTrue((dist/"index.html").is_file(),"Run npm ci and npm run build in dashboard")
        with tempfile.TemporaryDirectory() as tmp, TestClient(create_app(Path(tmp)/"db.sqlite")) as client:
            html=client.get("/dashboard/")
            self.assertEqual(html.status_code,200)
            self.assertIn("PulseFixture",html.text)
            urls=re.findall(r'(?:src|href)="(/dashboard/assets/[^"]+)"',html.text)
            self.assertEqual(len(urls),2)
            for url in urls:
                self.assertEqual(client.get(url).status_code,200)
            self.assertEqual(client.get("/health").json()["transport"],"simulated")
            self.assertEqual(client.get("/monitors").json(),[])
            rejected=client.post("/monitors",json={"url":"http://127.0.0.1/","interval_seconds":60})
            self.assertEqual(rejected.status_code,422)
            response=client.post("/monitors",json={"url":"https://example.com/","interval_seconds":60})
            self.assertEqual(response.status_code,200)
            m=response.json()
            self.assertEqual(m["state"],"unknown")
            self.assertEqual(client.post("/worker/tick").json()["processed"],1)
            self.assertEqual(client.get("/monitors").json()[0]["state"],"up")
            checks=client.get(f"/monitors/{m['id']}/checks").json()
            self.assertEqual(checks[0]["detail"],"simulated")
            self.assertEqual(checks[0]["status_code"],200)
            self.assertEqual(checks[0]["latency_ms"],25)
            self.assertEqual(client.get(f"/monitors/{m['id']}/events").json(),[])
