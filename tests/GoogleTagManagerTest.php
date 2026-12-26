<?php

declare(strict_types=1);

use ezoterik\googleTagManager\GoogleTagManager;
use PHPUnit\Framework\Attributes\DataProvider;
use PHPUnit\Framework\TestCase;
use yii\web\Application;
use yii\web\Request;
use yii\web\View;

/**
 * Exercises the Yii event and rendering boundary without booting an application
 * or opening a native session.
 */
final class GoogleTagManagerTest extends TestCase
{
    private mixed $previousApplication;
    private View $view;
    private InMemorySession $session;

    protected function setUp(): void
    {
        $this->previousApplication = \Yii::$app;
        $this->view = new View();
        $this->session = new InMemorySession();
        \Yii::$app = $this->application($this->createStub(Request::class));
    }

    protected function tearDown(): void
    {
        \Yii::$app = $this->previousApplication;
    }

    public static function requestCases(): iterable
    {
        yield 'GET' => [true, false, false, true, true];
        yield 'POST ignored by default' => [false, true, false, true, false];
        yield 'POST opted in' => [false, true, false, false, true];
        yield 'AJAX GET' => [true, false, true, true, false];
        yield 'AJAX POST opted in' => [false, true, true, false, false];
        yield 'other method' => [false, false, false, false, false];
    }

    #[DataProvider('requestCases')]
    public function testRendersOnlyOnEligibleRequestsAfterBeforeRequest(
        bool $isGet,
        bool $isPost,
        bool $isAjax,
        bool $ignorePost,
        bool $renders,
    ): void {
        $request = $this->createStub(Request::class);
        $request->method('getIsGet')->willReturn($isGet);
        $request->method('getIsPost')->willReturn($isPost);
        $request->method('getIsAjax')->willReturn($isAjax);
        $app = $this->application($request);
        \Yii::$app = $app;

        $manager = new GoogleTagManager(['tagManagerId' => 'TEST', 'isIgnorePostRequest' => $ignorePost]);
        $manager->bootstrap($app);

        self::assertSame('', $this->beginBody());

        $app->trigger(Application::EVENT_BEFORE_REQUEST);

        $body = $this->beginBody();
        if ($renders) {
            self::assertStringContainsString('ns.html?id=GTM-TEST', $body);
        } else {
            self::assertSame('', $body);
        }
    }

    public static function invalidContainers(): iterable
    {
        yield 'default null' => [[]];
        yield 'explicit null' => [['tagManagerId' => null]];
        yield 'empty id' => [['tagManagerId' => '']];
        yield 'whitespace id' => [['tagManagerId' => '   ']];
        yield 'empty layer' => [['tagManagerId' => 'TEST', 'dataLayerName' => '']];
    }

    #[DataProvider('invalidContainers')]
    public function testInvalidContainersEmitNoMarkupAndConsumeDelayedEvents(array $config): void
    {
        $manager = new GoogleTagManager($config);
        $manager->dataLayerPushItemDelay('event', 'queued');

        self::assertSame('', $this->render($manager));
        self::assertFalse($this->session->has($manager->sessionKey));
        self::assertSame([], $this->view->js);
    }

    public function testInlineInitializationPreservesPrefixAndPushesEventsInOrder(): void
    {
        $manager = new GoogleTagManager(['tagManagerId' => ' gtm-EXAMPLE ', 'dataLayerName' => 'customLayer']);
        $manager->dataLayerPushItemDelay(null, (object) ['event' => 'first']);
        $manager->dataLayerPushItemDelay('event', 'second');
        $manager->dataLayerPushItem('event', 'third');
        $manager->dataLayerPushItem(null, (object) ['event' => 'fourth']);

        $body = $this->render($manager);

        self::assertStringContainsString('<noscript>', $body);
        self::assertStringContainsString('ns.html?id=gtm-EXAMPLE', $body);
        self::assertStringContainsString('<script>', $body);
        self::assertStringContainsString("window,document,'script','customLayer','gtm-EXAMPLE'", $body);
        self::assertStringContainsString('window.customLayer = window.customLayer || [];', $body);
        self::assertStringContainsString(
            implode("\n", [
                'customLayer.push({"event":"first"});',
                'customLayer.push({"event":"second"});',
                'customLayer.push({"event":"third"});',
                'customLayer.push({"event":"fourth"});',
            ]),
            $body,
        );
        self::assertFalse($this->session->has($manager->sessionKey));
        self::assertSame([], $this->view->js);
    }

    public function testHeadInitializationKeepsNoscriptInBody(): void
    {
        $manager = new GoogleTagManager(['tagManagerId' => 'HEAD', 'isInitInHead' => true]);

        $body = $this->render($manager);

        self::assertStringContainsString('ns.html?id=GTM-HEAD', $body);
        self::assertStringNotContainsString('<script>', $body);
        self::assertCount(1, $this->view->js[View::POS_HEAD]);
        self::assertStringContainsString('gtm.js?id=', implode('', $this->view->js[View::POS_HEAD]));
    }

    public function testWithoutInitStillRendersNoscriptAndEventPushes(): void
    {
        $manager = new GoogleTagManager(['tagManagerId' => 'GTM-EXAMPLE', 'withoutInit' => true]);
        $manager->dataLayerPushItem('event', 'ready');

        $body = $this->render($manager);

        self::assertStringContainsString('ns.html?id=GTM-EXAMPLE', $body);
        self::assertStringContainsString('dataLayer.push({"event":"ready"});', $body);
        self::assertStringNotContainsString('gtm.js?id=', $body);
    }

    public function testHeadWithoutInitOnlyRegistersPushesForTheCallerLayer(): void
    {
        $this->view->registerJs('window.customLayer = [];', View::POS_HEAD);
        $manager = new GoogleTagManager([
            'tagManagerId' => 'GTM-EXAMPLE',
            'dataLayerName' => 'customLayer',
            'withoutInit' => true,
            'isInitInHead' => true,
        ]);
        $manager->dataLayerPushItem('event', 'ready');

        $body = $this->render($manager);

        self::assertStringContainsString('ns.html?id=GTM-EXAMPLE', $body);
        self::assertStringNotContainsString('<script>', $body);
        self::assertSame(
            ['window.customLayer = [];', "\ncustomLayer.push({\"event\":\"ready\"});"],
            array_values($this->view->js[View::POS_HEAD]),
        );
    }

    public function testAjaxCanDrainDelayedEventsWithoutRenderingTheView(): void
    {
        $request = $this->createStub(Request::class);
        $request->method('getIsAjax')->willReturn(true);
        $app = $this->application($request);
        \Yii::$app = $app;

        $manager = new GoogleTagManager([
            'tagManagerId' => 'AJAX',
            'dataLayerName' => 'ajaxLayer',
            'sessionKey' => 'ajax-events',
        ]);
        $manager->bootstrap($app);
        $app->trigger(Application::EVENT_BEFORE_REQUEST);
        $manager->dataLayerPushItemDelay('event', 'queued');
        $manager->dataLayerPushItem('event', 'current');

        self::assertSame('', $this->beginBody());
        self::assertSame('ajaxLayer.push({"event":"queued"});', $manager->renderDelayedEvents());
        self::assertFalse($this->session->has('ajax-events'));
        self::assertSame('', $manager->renderDelayedEvents());
    }

    public function testClientPushEncodesTheLayerNameAndVariables(): void
    {
        self::assertSame('', GoogleTagManager::getClientDataLayerPush([]));
        self::assertSame(
            'custom&amp;layer.push({"event":"quoted\\" value","count":1});',
            GoogleTagManager::getClientDataLayerPush(['event' => 'quoted" value', 'count' => 1], 'custom&layer'),
        );
    }

    private function render(GoogleTagManager $manager): string
    {
        $this->view->on(View::EVENT_BEGIN_BODY, [$manager, 'renderCode']);

        return $this->beginBody();
    }

    private function beginBody(): string
    {
        ob_start();

        try {
            $this->view->beginBody();

            // Yii adds a placeholder for registered body scripts before dispatching the event.
            return substr(ob_get_contents(), strlen(View::PH_BODY_BEGIN));
        } finally {
            ob_end_clean();
        }
    }

    private function application(Request $request): Application
    {
        /**
         * Supplies only the app services the widget reads, keeping the real Yii event dispatcher.
         */
        return new class ($request, $this->view, $this->session) extends Application {
            public function __construct(
                private readonly Request $request,
                private readonly View $view,
                private readonly InMemorySession $session,
            ) {
                // Skip Yii startup and provide only the services used by the widget.
            }

            public function getRequest(): Request
            {
                return $this->request;
            }

            public function getView(): View
            {
                return $this->view;
            }

            public function getSession(): InMemorySession
            {
                return $this->session;
            }
        };
    }
}
