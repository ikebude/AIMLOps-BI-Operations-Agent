HOST ?= 127.0.0.1
PORT ?= 8000

.PHONY: install seed evaluate test load api app demo

install:
	pip install -r requirements.txt -c constraints.txt

seed:
	python -m src.bi_agent.seed

evaluate:
	python -m src.bi_agent.evaluate

test:
	pytest -q

load:
	python -m src.bi_agent.load_check

api:
	uvicorn src.bi_agent.api:app --host $(HOST) --port $(PORT) --reload

app:
	streamlit run legacy/streamlit_app.py --server.address $(HOST)

demo: evaluate app
