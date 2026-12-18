
pyinstaller --name CoverFetcher --windowed --add-data "cover_fetcher/assets:assets" --add-data "cover_fetcher/app_config.json:." --exclude-module textual --exclude-module textual_image -y main.py