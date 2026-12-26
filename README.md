# Google Tag Manager for Yii2

[![Latest Stable Version](https://poser.pugx.org/ezoterik/yii2-google-tag-manager/v/stable)](https://packagist.org/packages/ezoterik/yii2-google-tag-manager)
[![Total Downloads](https://poser.pugx.org/ezoterik/yii2-google-tag-manager/downloads)](https://packagist.org/packages/ezoterik/yii2-google-tag-manager)
[![Latest Unstable Version](https://poser.pugx.org/ezoterik/yii2-google-tag-manager/v/unstable)](https://packagist.org/packages/ezoterik/yii2-google-tag-manager)
[![License](https://poser.pugx.org/ezoterik/yii2-google-tag-manager/license)](https://packagist.org/packages/ezoterik/yii2-google-tag-manager)

Integrate Google Tag Manager with a Yii2 web application and push events to its data layer.

## Installation

Run Composer from your Yii2 application directory.

```sh
composer require ezoterik/yii2-google-tag-manager
```

The extension requires `yiisoft/yii2` `~2.0.13`.

## Setup

Add the following entries to your Yii web application configuration. If `bootstrap` and `components` already exist,
merge the new entries into them.

```php
'bootstrap' => ['googleTagManager'],
'components' => [
    'googleTagManager' => [
        'class' => 'ezoterik\googleTagManager\GoogleTagManager',
        'tagManagerId' => 'GTM-XXXXXXX',
    ],
],
```

Use a standard Yii layout that calls `head()`, `beginBody()`, and `endBody()` between `beginPage()` and `endPage()`. The
component accepts a container ID with or without the `GTM-` prefix. A `null` (default), empty, or whitespace-only ID
disables GTM markup.

- By default, the component renders on non-AJAX GET requests. Set `isIgnorePostRequest` to `false` to include non-AJAX
  POST requests.
- `dataLayerName` defaults to `dataLayer`. Use a valid JavaScript identifier for a custom name.
- Set `isInitInHead` to `true` to move the initialization script and event pushes to the document head. The `<noscript>`
  iframe stays in the body.
- Set `withoutInit` to `true` if your application loads GTM and initializes the named data layer before the event pushes
  run. The extension still emits the event pushes and the `<noscript>` iframe.
- Use only trusted configuration and event data for generated inline scripts.

## Usage

Queue an event in the session for the next eligible page render.

```php
Yii::$app->googleTagManager->dataLayerPushItemDelay('event', 'example_event');
```

Push an event object on the current page.

```php
Yii::$app->googleTagManager->dataLayerPushItem(null, (object)[
    'event' => 'view_item',
    'ecommerce' => (object)[
        'currency' => 'UAH',
        'value' => '500',
        'items' => [
            (object)[
                'item_name' => 'Product name',
                'item_id' => '12345',
                'price' => '500',
                'item_brand' => 'Analytics',
                'item_category' => 'Very Good Category',
                'item_category2' => 'Very Good Category 2',
                'item_category3' => 'Very Good Category 3',
                'item_category4' => 'Very Good Category 4',
                'item_variant' => 'full',
                'item_list_name' => 'sales',
                'item_list_id' => 'sales2022',
            ],
        ],
    ],
]);
```

Page rendering consumes queued events before processing current-page pushes, even if a disabled container ID or empty
data layer name prevents markup from rendering.

For AJAX flows, call `renderDelayedEvents()` directly to get the queued JavaScript pushes for browser execution. The
call consumes the session queue once. It returns an empty string when the container ID is disabled, including when there
were queued events.

## Development

Contributors need Git, Docker with Docker Compose, GNU Make, and Python 3.10+ on a host that supports `flock` for the QA
runner and its tests. The PHP 8.2+ development tools run in containers.

```sh
git clone https://github.com/ezoterik/yii2-google-tag-manager.git
cd yii2-google-tag-manager
make setup
make qa
```

`make setup` builds the PHP images and installs dependencies in separate Docker volumes for PHP 8.2, 8.4, and 8.5. The
checkout is mounted read-only and the Composer download cache is shared.

- `make qa` runs validation, lint, and tests. The latest run's logs and `summary.json` are written to `var/qa/latest/`.
- `make test` runs PHPUnit and the host QA runner tests.
- `make audit` checks the PHP 8.2 workspace's locked dependencies for known security advisories. `make outdated` reports
  outdated direct dependencies in that workspace. Both require network access.
- `make help` lists the available targets.

The default QA run checks PHP 8.6 compatibility by running PHPUnit on PHP 8.6 with dependencies installed on PHP 8.5.
Yii 2.0.56 requires `ezyang/htmlpurifier` `^4.17`. The resolved release, 4.19.1, declares PHP support through 8.5. To
retry a strict dependency install and checks on PHP 8.6, run the following commands when the upstream requirements
permit it.

```sh
make install-php86
make qa-php86
```
