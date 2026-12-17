FROM node:24-alpine AS deps

WORKDIR /app

COPY package.json package-lock.json ./
RUN npm ci

FROM deps AS dev

COPY . .

EXPOSE 8001

CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]

FROM deps AS build

COPY . .
RUN npm run build

FROM nginx:1.31-alpine AS production

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html

EXPOSE 80

# Pod 终止时 kubelet 默认发 SIGTERM；nginx 需要 SIGQUIT 才会优雅排空连接与 worker。
STOPSIGNAL SIGQUIT

CMD ["nginx", "-g", "daemon off;"]
