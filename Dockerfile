# Alleen de website: pagina + nginx-config. De data (kast/) komt er bij het starten
# read-only bij als mount op /kast; die zit nooit in de image.
FROM nginx:1.27-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY site/ /usr/share/nginx/html/
