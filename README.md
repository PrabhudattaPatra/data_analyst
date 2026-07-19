# CSV Cleaning Agent UI

A two-service implementation of the CSV-cleaning agent:

- `backend/`: FastAPI + LangGraph + Daytona
- `frontend/`: Streamlit user interface

The frontend follows the supplied workflow:

1. Upload a CSV and enter a problem statement.
2. Start the agent.
3. Display agent progress in a chat-style workspace.
4. Open a modal whenever the planner calls `ask_user`.
5. Allow one of three options or a custom text answer.
6. Display the final response and download buttons for `results.csv` and `report.md`.

## Project structure

```text
ai_agent_streamlit/
├── backend/
│   ├── app/
│   │   ├── agent_graph.py
│   │   ├── main.py
│   │   ├── models.py
│   │   ├── run_manager.py
│   │   └── settings.py
│   ├── runtime/
│   ├── skills/
│   ├── .env.example
│   ├── Dockerfile
│   └── requirements.txt
├── frontend/
│   ├── .streamlit/config.toml
│   ├── api_client.py
│   ├── app.py
│   ├── styles.css
│   ├── Dockerfile
│   └── requirements.txt
└── docker-compose.yml
```

## Important integration notes

### CSV profiler package

The supplied backend imports:

```python
from csv_profiler_langchain_tool import profile_csv_dataset
```

That package was not identifiable as a public dependency, so it is intentionally not pinned in `backend/requirements.txt`. Install your existing local/private package into the backend environment before running the app.

### Skills directory

Place the planner skill files under:

```text
backend/skills/
```

The default virtual filesystem root is the `backend/` directory, so the agent source `/skills/` maps to `backend/skills/`.

### Output paths

The coding prompt requires:

```text
/home/daytona/results.csv
/home/daytona/report.md
```

The backend also checks `/home/daytona/result.csv` as a compatibility fallback, but exposes the downloaded file to the UI as `results.csv`.

## Local setup

Python 3.11 or later is recommended.

### 1. Start the backend

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
# Windows: .venv\Scripts\activate

pip install -r requirements.txt
pip install /path/to/your/csv_profiler_langchain_tool_package

cp .env.example .env
# Fill in DAYTONA_API_KEY and FIREWORKS_API_KEY

uvicorn app.main:app --reload --port 8000
```

### 2. Start the frontend

In another terminal:

```bash
cd frontend
python -m venv .venv
source .venv/bin/activate
# Windows: .venv\Scripts\activate

pip install -r requirements.txt

BACKEND_URL=http://localhost:8000 streamlit run app.py
```

On Windows PowerShell:

```powershell
$env:BACKEND_URL="http://localhost:8000"
streamlit run app.py
```

Open the Streamlit URL, normally `http://localhost:8501`.

## Docker Compose

Copy `backend/.env.example` to `backend/.env`, fill in the keys, then run:

```bash
docker compose up --build
```

The frontend is available at `http://localhost:8501` and the backend API at `http://localhost:8000`.

The private CSV profiler package must be made available during the backend image build. For a private wheel, copy it into `backend/` and add an install line to `backend/Dockerfile`.

## API flow

### Start a run

`POST /api/runs` as multipart form data:

- `dataset`: CSV file
- `problem_statement`: text

The endpoint returns immediately with a run ID. The workflow executes in a backend worker thread.

### Poll status

`GET /api/runs/{run_id}`

Possible statuses:

- `queued`
- `running`
- `waiting_for_human`
- `completed`
- `failed`

### Answer a planner question

`POST /api/runs/{run_id}/answer`

```json
{
  "question_id": "question UUID",
  "answer": "selected option or custom answer"
}
```

### Download artifacts

- `GET /api/runs/{run_id}/artifacts/results.csv`
- `GET /api/runs/{run_id}/artifacts/report.md`

## Production considerations

This starter keeps runs, LangGraph checkpoints, downloaded artifacts, and Daytona runtime handles in backend process memory. It is suitable for a local prototype or a single backend worker.

For production:

- Replace `InMemorySaver` with a durable LangGraph checkpointer.
- Store run metadata and artifacts in a database/object store.
- Use a job queue instead of an in-process thread pool.
- Add authentication and per-user authorization.
- Add run expiration and sandbox cleanup policies.
- Avoid multiple Uvicorn workers until run state is moved out of process.
