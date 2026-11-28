# Serwer licencji Anarchia AutoBuyer - obraz do darmowego hostingu (Render / Koyeb / Fly.io).
FROM eclipse-temurin:21-jdk

WORKDIR /app
COPY LicenseServer.java .
COPY licenses.txt .

# Hosting zwykle narzuca port przez zmienna PORT; lokalnie domyslnie 8080.
ENV PORT=8080

# Uruchomienie bezposrednio ze zrodla (JDK 21 to potrafi).
CMD ["sh", "-c", "java LicenseServer.java"]
