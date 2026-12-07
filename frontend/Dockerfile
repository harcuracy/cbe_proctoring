FROM node:24-alpine AS build
WORKDIR /workspace
COPY package.json package-lock.json ./
COPY frontend/package.json ./frontend/package.json
RUN npm ci --workspace frontend --include-workspace-root
COPY frontend ./frontend
RUN npm run build

FROM nginx:stable-alpine
ENV BACKEND_UPSTREAM=backend:8000
COPY frontend/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /workspace/frontend/dist /usr/share/nginx/html
EXPOSE 80
