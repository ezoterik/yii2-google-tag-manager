ARG PHP_VERSION=8.2
FROM php:${PHP_VERSION}-cli

RUN apt-get update \
    && apt-get install -y --no-install-recommends git rsync unzip util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /src /work /tmp/composer-cache \
    && chmod 0777 /work /tmp/composer-cache

# Some PHP CLI images do not include mbstring.
RUN if ! php -m | grep -qx mbstring; then \
        apt-get update \
        && apt-get install -y --no-install-recommends libonig-dev \
        && docker-php-ext-install mbstring \
        && rm -rf /var/lib/apt/lists/*; \
    fi \
    && if ! php -m | grep -qx mbstring; then \
        echo "Required PHP extension is missing: mbstring" >&2; \
        exit 1; \
    fi

COPY --from=composer:2 /usr/bin/composer /usr/bin/composer
COPY docker/php/dev-entrypoint docker/php/php-lint /usr/local/bin/
RUN chmod 0755 /usr/local/bin/dev-entrypoint /usr/local/bin/php-lint

ENV COMPOSER_CACHE_DIR=/tmp/composer-cache
ENV HOME=/tmp
ENV XDG_CACHE_HOME=/tmp/.cache
WORKDIR /work
ENTRYPOINT ["dev-entrypoint"]
