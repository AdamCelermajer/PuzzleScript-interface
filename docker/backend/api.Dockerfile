FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
# Same versions as uv.lock (direct and transitive); update both together.
RUN pip install --no-cache-dir fastapi==0.137.1 uvicorn==0.49.0 requests==2.34.2 starlette==1.3.1 pydantic==2.13.4 pydantic-core==2.46.4 typing-inspection==0.4.2 annotated-types==0.7.0 annotated-doc==0.0.4 typing-extensions==4.15.0 anyio==4.14.0 h11==0.16.0 click==8.4.1 urllib3==2.7.0 idna==3.18 certifi==2026.6.17 charset-normalizer==3.4.7
COPY puzzlescript_interface/__init__.py ./puzzlescript_interface/
COPY puzzlescript_interface/api/ ./puzzlescript_interface/api/
RUN useradd --create-home backend
USER backend
CMD ["python", "-m", "puzzlescript_interface.api.main"]
