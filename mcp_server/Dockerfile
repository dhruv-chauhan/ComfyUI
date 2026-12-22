FROM node:22-slim AS auth
WORKDIR /ui
COPY dashboard/package*.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund

FROM python:3.12-slim
WORKDIR /service
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY *.py ./
COPY dashboard/*.html dashboard/*.css dashboard/*.js ./dashboard/
COPY --from=auth /ui/node_modules/@azure/msal-browser/lib/msal-browser.min.js ./dashboard/msal.js
USER 10001
EXPOSE 8000
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
