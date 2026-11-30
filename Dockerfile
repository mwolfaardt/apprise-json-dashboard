# Use a lightweight official Python image
FROM python:3.11-slim

# Set the working directory inside the container
WORKDIR /app

# Copy the requirements file and install dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the rest of your app code and templates into the container
COPY . .

# Persist TinyDB data in /app/data
ENV DB_PATH=/app/data/events.json
ENV FLASK_DEBUG=false
VOLUME ["/app/data"]

# Expose port 5000 to the outside world
EXPOSE 5000

# Run the application
CMD ["python", "app.py"]
