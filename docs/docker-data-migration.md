# Перенос данных гайда в Docker volume

В новой конфигурации Compose volume `welcomebot-data` хранит SQLite-базу
протоколов и `storage.json`. При старте приложение копирует старый
`/app/storage.json` в каталог данных, только если `/app/data/storage.json`
ещё не существует.

Если актуальный гайд остался только в старом контейнере, перенесите его
до пересоздания этого контейнера. Команды ниже предназначены для Linux shell.

1. Найдите имя старого контейнера (`docker ps`) и остановите его, чтобы
   `storage.json` не изменился во время копирования. Остановка не удаляет
   контейнер или его файловую систему:

   ```bash
   docker stop <старый-контейнер>
   docker cp <старый-контейнер>:/app/storage.json ./storage.json.from-old-container
   ```

   Не удаляйте старый контейнер и локальную копию до проверки нового бота.
   Если перенос нужно отложить, старый бот можно снова запустить:
   `docker start <старый-контейнер>`.

2. Создайте volume. Если он уже существует, Docker оставит его данные:

   ```bash
   docker volume create welcomebot-data
   ```

3. Скопируйте файл **только если** в volume ещё нет `storage.json`.
   Команда завершится ошибкой вместо перезаписи существующего файла:

   ```bash
   docker run --rm \
     -v welcomebot-data:/data \
     -v "$PWD/storage.json.from-old-container:/source/storage.json:ro" \
     alpine sh -c '
       if [ -e /data/storage.json ]; then
         echo "Отказ: /data/storage.json уже существует; данные не изменены."
         exit 1
       fi
       cp /source/storage.json /data/storage.json
     '
   ```

   Если файл уже существует, сначала сделайте резервную копию и проверьте
   его содержимое. Не удаляйте и не заменяйте его без явного решения.

4. Обновите приложение:

   ```bash
   docker compose up -d --build
   ```

`docker compose down` сохраняет именованный volume. Не используйте
`docker compose down -v`, если не хотите удалить базу и гайд.

Резервную копию всего volume можно создать так:

```bash
docker run --rm \
  -v welcomebot-data:/data \
  -v "$PWD:/backup" \
  alpine sh -c 'tar -czf /backup/welcomebot-data.tar.gz -C /data .'
```
