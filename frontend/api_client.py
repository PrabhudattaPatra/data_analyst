from __future__ import annotations

from typing import Any

import requests


class APIError(RuntimeError):
    pass


class AgentAPI:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()

    def health(self) -> bool:
        try:
            response = self.session.get(
                f"{self.base_url}/health",
                timeout=5,
            )
            return response.ok
        except requests.RequestException:
            return False

    def upload_dataset(
        self,
        *,
        filename: str,
        dataset_bytes: bytes,
        mode: str,
    ) -> dict[str, Any]:
        response = self.session.post(
            f"{self.base_url}/api/uploads",
            data={"mode": mode},
            files={
                "dataset": (
                    filename,
                    dataset_bytes,
                    "text/csv",
                )
            },
            # Sandbox creation can take longer than a normal API request.
            timeout=180,
        )
        return self._json(response)

    def start_run(
        self,
        *,
        run_id: str,
        problem_statement: str,
    ) -> dict[str, Any]:
        response = self.session.post(
            f"{self.base_url}/api/runs/{run_id}/start",
            json={"problem_statement": problem_statement},
            timeout=20,
        )
        return self._json(response)

    def get_run(self, run_id: str) -> dict[str, Any]:
        response = self.session.get(
            f"{self.base_url}/api/runs/{run_id}",
            timeout=15,
        )
        return self._json(response)

    def answer(
        self,
        *,
        run_id: str,
        question_id: str,
        answer: str,
    ) -> dict[str, Any]:
        response = self.session.post(
            f"{self.base_url}/api/runs/{run_id}/answer",
            json={
                "question_id": question_id,
                "answer": answer,
            },
            timeout=20,
        )
        return self._json(response)


    def start_analysis(self, run_id: str) -> dict[str, Any]:
        response = self.session.post(
            f"{self.base_url}/api/runs/{run_id}/analysis/start",
            timeout=20,
        )
        return self._json(response)

    def send_analysis_message(
        self,
        *,
        run_id: str,
        message: str,
    ) -> dict[str, Any]:
        response = self.session.post(
            f"{self.base_url}/api/runs/{run_id}/analysis/messages",
            json={"message": message},
            timeout=20,
        )
        return self._json(response)

    def answer_analysis(
        self,
        *,
        run_id: str,
        question_id: str,
        answer: str,
    ) -> dict[str, Any]:
        response = self.session.post(
            f"{self.base_url}/api/runs/{run_id}/analysis/answer",
            json={
                "question_id": question_id,
                "answer": answer,
            },
            timeout=20,
        )
        return self._json(response)

    def get_analysis_file(
        self,
        *,
        run_id: str,
        file_id: str,
    ) -> bytes:
        response = self.session.get(
            (
                f"{self.base_url}/api/runs/{run_id}"
                f"/analysis/files/{file_id}"
            ),
            timeout=90,
        )
        if not response.ok:
            self._raise(response)
        return response.content

    def get_artifact(
        self,
        *,
        run_id: str,
        artifact_name: str,
    ) -> bytes:
        response = self.session.get(
            (
                f"{self.base_url}/api/runs/{run_id}"
                f"/artifacts/{artifact_name}"
            ),
            timeout=60,
        )
        if not response.ok:
            self._raise(response)
        return response.content

    def delete_run(self, run_id: str) -> None:
        response = self.session.delete(
            f"{self.base_url}/api/runs/{run_id}",
            timeout=10,
        )
        if response.status_code not in {204, 404}:
            self._raise(response)

    def _json(self, response: requests.Response) -> dict[str, Any]:
        if not response.ok:
            self._raise(response)
        return response.json()

    @staticmethod
    def _raise(response: requests.Response) -> None:
        try:
            payload = response.json()
            detail = payload.get("detail", payload)
        except ValueError:
            detail = response.text or response.reason
        raise APIError(f"{response.status_code}: {detail}")