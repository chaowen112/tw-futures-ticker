FROM sinotrade/shioaji:latest

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY config.py /app/config.py
COPY ticker.py /app/ticker.py
COPY decision_dispatcher.py /app/decision_dispatcher.py
COPY start.sh /app/start.sh
RUN chmod +x /app/start.sh
CMD ["/app/start.sh"]
