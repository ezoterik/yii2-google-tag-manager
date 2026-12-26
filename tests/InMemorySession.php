<?php

declare(strict_types=1);

use yii\web\Session;

/**
 * Holds queued events for one test without touching PHP's session globals or storage.
 */
final class InMemorySession extends Session
{
    private array $values = [];

    public function init(): void
    {
        // Yii would register a native session shutdown handler.
    }

    public function get(mixed $key, mixed $defaultValue = null): mixed
    {
        return $this->values[$key] ?? $defaultValue;
    }

    public function has(mixed $key): bool
    {
        return array_key_exists($key, $this->values);
    }

    public function set(mixed $key, mixed $value): void
    {
        $this->values[$key] = $value;
    }

    public function remove(mixed $key): mixed
    {
        $value = $this->get($key);
        unset($this->values[$key]);

        return $value;
    }
}
