FROM nginx:alpine
ENV CORE_API_URL=http://clourithai-core:8000
ENV NGINX_ENVSUBST_FILTER=^CORE_API_URL$
COPY index.html styles.css app.js /usr/share/nginx/html/
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
EXPOSE 80
