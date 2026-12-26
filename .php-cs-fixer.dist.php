<?php

declare(strict_types=1);

use PhpCsFixer\Config;
use PhpCsFixer\Finder;

$finder = Finder::create()
    ->in(__DIR__ . '/tests')
    ->append([__DIR__ . '/GoogleTagManager.php', __FILE__]);

return (new Config())
    ->setFinder($finder)
    ->setUsingCache(false)
    ->setRules([
        'encoding' => true,
        'line_ending' => true,
        'lowercase_keywords' => true,
        'no_extra_blank_lines' => true,
        'no_unused_imports' => true,
        'ordered_imports' => ['sort_algorithm' => 'alpha'],
        'no_trailing_whitespace' => true,
        'no_whitespace_in_blank_line' => true,
        'single_blank_line_at_eof' => true,
        'single_quote' => true,
        'visibility_required' => ['elements' => ['method']],
    ]);
