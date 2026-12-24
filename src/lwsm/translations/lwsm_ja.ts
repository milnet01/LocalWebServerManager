<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE TS>
<TS version="2.1" language="ja" sourcelanguage="en">
<context>
    <name>ActionsDialog</name>
    <message>
        <source>Custom actions for %1</source>
        <translation>%1 のカスタムアクション</translation>
    </message>
    <message>
        <source>Custom actions</source>
        <translation>カスタムアクション</translation>
    </message>
    <message>
        <source>&amp;Add…</source>
        <translation>追加(&amp;A)…</translation>
    </message>
    <message>
        <source>&amp;Edit…</source>
        <translation>編集(&amp;E)…</translation>
    </message>
    <message>
        <source>&amp;Remove</source>
        <translation>削除(&amp;R)</translation>
    </message>
    <message>
        <source>Move &amp;up</source>
        <translation>上へ(&amp;U)</translation>
    </message>
    <message>
        <source>Move &amp;down</source>
        <translation>下へ(&amp;D)</translation>
    </message>
    <message>
        <source>Not usable: %1</source>
        <translation>使用できません: %1</translation>
    </message>
    <message>
        <source>Opens %1</source>
        <translation>%1 を開く</translation>
    </message>
    <message>
        <source>Opens %1 on the project&apos;s port</source>
        <translation>プロジェクトのポートで %1 を開く</translation>
    </message>
    <message>
        <source>Runs: %1</source>
        <translation>実行: %1</translation>
    </message>
    <message>
        <source>Edit action</source>
        <translation>アクションを編集</translation>
    </message>
    <message>
        <source>Add action</source>
        <translation>アクションを追加</translation>
    </message>
    <message>
        <source>&amp;Label</source>
        <translation>ラベル(&amp;L)</translation>
    </message>
    <message>
        <source>&amp;What it does</source>
        <translation>動作(&amp;W)</translation>
    </message>
    <message>
        <source>&amp;File</source>
        <translation>ファイル(&amp;F)</translation>
    </message>
    <message>
        <source>&amp;Browse…</source>
        <translation>参照(&amp;B)…</translation>
    </message>
    <message>
        <source>Web &amp;address</source>
        <translation>Web アドレス(&amp;A)</translation>
    </message>
    <message>
        <source>Use the project&apos;s &amp;port</source>
        <translation>プロジェクトのポートを使う(&amp;P)</translation>
    </message>
    <message>
        <source>Co&amp;mmand</source>
        <translation>コマンド(&amp;M)</translation>
    </message>
    <message>
        <source>Open a file</source>
        <translation>ファイルを開く</translation>
    </message>
    <message>
        <source>Open a web page</source>
        <translation>Web ページを開く</translation>
    </message>
    <message>
        <source>Run a command</source>
        <translation>コマンドを実行する</translation>
    </message>
    <message>
        <source>Only when the project is &amp;running</source>
        <translation>プロジェクトの実行中のみ(&amp;R)</translation>
    </message>
    <message>
        <source>Choose a file</source>
        <translation>ファイルを選択</translation>
    </message>
    <message>
        <source>The command cannot be read: %1</source>
        <translation>コマンドを読み取れません: %1</translation>
    </message>
    <message>
        <source>Not saved: %1</source>
        <translation>保存していません: %1</translation>
    </message>
</context>
<context>
    <name>Core</name>
    <message numerus="yes">
        <source>more than %1 actions; only the first are used</source>
        <translation>
            <numerusform>アクションが多すぎます。使用するのは先頭の %1 個だけです</numerusform>
        </translation>
    </message>
    <message>
        <source>not valid JSON</source>
        <translation>有効な JSON ではありません</translation>
    </message>
    <message>
        <source>not a JSON object</source>
        <translation>JSON オブジェクトではありません</translation>
    </message>
    <message>
        <source>kind %1 is not one of %2</source>
        <translation>kind %1 は %2 のいずれでもありません</translation>
    </message>
    <message numerus="yes">
        <source>argv must be a list of 1 to %1 strings</source>
        <translation>
            <numerusform>argv は 1～%1 個の文字列のリストにしてください</numerusform>
        </translation>
    </message>
    <message>
        <source>an argv element</source>
        <translation>argv の要素</translation>
    </message>
    <message>
        <source>label is missing or not text</source>
        <translation>label がないか、文字列ではありません</translation>
    </message>
    <message numerus="yes">
        <source>label must be 1 to %1 characters</source>
        <translation>
            <numerusform>label は 1～%1 文字にしてください</numerusform>
        </translation>
    </message>
    <message>
        <source>label holds a control or format character</source>
        <translation>label に制御文字または書式文字が含まれています</translation>
    </message>
    <message numerus="yes">
        <source>%1 must be text of 1 to %2 characters</source>
        <translation>
            <numerusform>%1 は 1～%2 文字の文字列にしてください</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 holds a NUL character</source>
        <translation>%1 に NUL 文字が含まれています</translation>
    </message>
    <message>
        <source>%1 must be true or false</source>
        <translation>%1 は true か false にしてください</translation>
    </message>
    <message>
        <source>url is not a valid web address</source>
        <translation>url が有効な Web アドレスではありません</translation>
    </message>
    <message>
        <source>url must start with http:// or https://</source>
        <translation>url は http:// か https:// で始めてください</translation>
    </message>
    <message>
        <source>url names no host</source>
        <translation>url にホスト名がありません</translation>
    </message>
    <message>
        <source>url carries a user name or password</source>
        <translation>url にユーザー名またはパスワードが含まれています</translation>
    </message>
    <message>
        <source>url names a port, and the project&apos;s port was asked for</source>
        <translation>プロジェクトのポートを使う設定なのに、url にもポートが指定されています</translation>
    </message>
    <message>
        <source>the project has no port to open the page on</source>
        <translation>プロジェクトにポートがないため、ページを開けません</translation>
    </message>
    <message>
        <source>%1 did not answer in time</source>
        <translation>%1 から時間内に応答がありませんでした</translation>
    </message>
    <message>
        <source>%1 does not exist</source>
        <translation>%1 は存在しません</translation>
    </message>
    <message>
        <source>%1 is outside the project</source>
        <translation>%1 はプロジェクトの外にあります</translation>
    </message>
    <message>
        <source>%1 cannot be read (%2)</source>
        <translation>%1 を読み取れません (%2)</translation>
    </message>
    <message>
        <source>%1 is neither a folder nor a regular file</source>
        <translation>%1 はフォルダーでも通常のファイルでもありません</translation>
    </message>
    <message>
        <source>%1 is a desktop entry, which opening would run</source>
        <translation>%1 はデスクトップエントリーのため、開くと実行されてしまいます</translation>
    </message>
    <message>
        <source>%1 is executable, which opening could run</source>
        <translation>%1 は実行可能ファイルのため、開くと実行されるおそれがあります</translation>
    </message>
    <message>
        <source>%1 is unreadable, so a change to it could not re-arm the confirmation</source>
        <translation>%1 を読み取れないため、変更されても再確認を求めることができません</translation>
    </message>
    <message>
        <source>log path is not a regular file</source>
        <translation>ログのパスが通常のファイルではありません</translation>
    </message>
    <message>
        <source>log path has another hard link</source>
        <translation>ログのパスに別のハードリンクがあります</translation>
    </message>
    <message>
        <source>log path is owned by another user</source>
        <translation>ログのパスの所有者が別のユーザーです</translation>
    </message>
    <message>
        <source>the app&apos;s path is not valid UTF-8, which a login entry cannot name</source>
        <translation>アプリのパスが有効な UTF-8 ではないため、ログイン時の自動起動に登録できません</translation>
    </message>
    <message>
        <source>the app&apos;s path holds a control character, which a login entry cannot name</source>
        <translation>アプリのパスに制御文字が含まれているため、ログイン時の自動起動に登録できません</translation>
    </message>
    <message>
        <source>%1: could not be removed (%2)</source>
        <translation>%1: 削除できませんでした (%2)</translation>
    </message>
    <message>
        <source>did not answer in time</source>
        <translation>時間内に応答がありませんでした</translation>
    </message>
    <message>
        <source>a file or folder it uses did not answer in time</source>
        <translation>使用するファイルまたはフォルダーから時間内に応答がありませんでした</translation>
    </message>
    <message>
        <source>its folder did not answer in time</source>
        <translation>フォルダーから時間内に応答がありませんでした</translation>
    </message>
    <message>
        <source>refusing to open %1: not an http(s) URL</source>
        <translation>%1 は http(s) の URL ではないため、開きません</translation>
    </message>
    <message>
        <source>could not launch %1: %2</source>
        <translation>%1 を起動できませんでした: %2</translation>
    </message>
    <message>
        <source>%1 holds no Compose file (%2)</source>
        <translation>%1 に Compose ファイルがありません (%2)</translation>
    </message>
    <message>
        <source>its answer is too large to read</source>
        <translation>応答が大きすぎて読み取れません</translation>
    </message>
    <message>
        <source>Docker did not answer in a form this app can read</source>
        <translation>Docker の応答は、このアプリでは読み取れない形式でした</translation>
    </message>
    <message numerus="yes">
        <source>Docker did not answer within %1 seconds</source>
        <translation>
            <numerusform>Docker が %1 秒以内に応答しませんでした</numerusform>
        </translation>
    </message>
    <message>
        <source>Docker did not answer: it is not installed</source>
        <translation>Docker が応答しません: インストールされていません</translation>
    </message>
    <message>
        <source>Docker did not answer: %1</source>
        <translation>Docker が応答しません: %1</translation>
    </message>
    <message>
        <source>Your account may not use Docker. An administrator can add it to the &quot;docker&quot; group; log out and in afterwards. Anyone in that group has full control of this computer.</source>
        <translation>お使いのアカウントには Docker を使う権限がありません。管理者に頼んで &quot;docker&quot; グループに追加してもらい、ログアウトしてからログインし直してください。このグループのメンバーは、このコンピューターを完全に制御できます。</translation>
    </message>
    <message>
        <source>Docker is not running. Start it, then try again.</source>
        <translation>Docker が動作していません。Docker を起動してから、もう一度お試しください。</translation>
    </message>
    <message>
        <source>Docker did not answer</source>
        <translation>Docker が応答しませんでした</translation>
    </message>
    <message>
        <source>%1 runs in Docker, and Docker is not installed. Install Docker and its Compose plugin, then press Start again. This version cannot use Podman instead.</source>
        <translation>%1 の実行には Docker が必要ですが、インストールされていません。Docker と Compose プラグインをインストールしてから、もう一度「起動」を押してください。このバージョンでは、代わりに Podman を使うことはできません。</translation>
    </message>
    <message>
        <source>%1 runs in Docker, and Docker is not installed. Install Docker and its Compose plugin, then press Start again.</source>
        <translation>%1 の実行には Docker が必要ですが、インストールされていません。Docker と Compose プラグインをインストールしてから、もう一度「起動」を押してください。</translation>
    </message>
    <message>
        <source>Docker is installed, but its Compose plugin is not. Install the plugin; most systems call it docker-compose-plugin, docker-compose-v2 or docker-compose.</source>
        <translation>Docker はインストールされていますが、Compose プラグインがありません。プラグインをインストールしてください。パッケージ名は、多くのシステムで docker-compose-plugin、docker-compose-v2、docker-compose のいずれかです。</translation>
    </message>
    <message>
        <source>%1 was not started: Docker already has containers called %2 from another folder, and starting would replace them. Add a line such as name: my-site at the top of this project&apos;s Compose file, or change COMPOSE_PROJECT_NAME if its .env file sets that, or remove the other containers.</source>
        <translation>%1 を起動しませんでした。Docker には別のフォルダーから作られた %2 という名前のコンテナがすでにあり、起動すると置き換えられてしまいます。このプロジェクトの Compose ファイルの先頭に name: my-site のような行を追加するか、.env ファイルで COMPOSE_PROJECT_NAME が設定されている場合はそれを変更するか、既存のコンテナを削除してください。</translation>
    </message>
    <message>
        <source>%1 was not started: Docker already has containers called %2 from %3, and starting would replace them. Add a line such as name: my-site at the top of this project&apos;s Compose file, or change COMPOSE_PROJECT_NAME if its .env file sets that, or remove the other containers.</source>
        <translation>%1 を起動しませんでした。Docker には %3 から作られた %2 という名前のコンテナがすでにあり、起動すると置き換えられてしまいます。このプロジェクトの Compose ファイルの先頭に name: my-site のような行を追加するか、.env ファイルで COMPOSE_PROJECT_NAME が設定されている場合はそれを変更するか、既存のコンテナを削除してください。</translation>
    </message>
    <message numerus="yes">
        <source>Docker Compose did not finish reading %1&apos;s files within %2 seconds</source>
        <translation>
            <numerusform>Docker Compose が %2 秒以内に %1 のファイルを読み終えませんでした</numerusform>
        </translation>
    </message>
    <message>
        <source>Docker Compose cannot read %1&apos;s files. To see why, run docker compose config in its folder.</source>
        <translation>Docker Compose が %1 のファイルを読み取れません。原因を調べるには、プロジェクトのフォルダーで docker compose config を実行してください。</translation>
    </message>
    <message numerus="yes">
        <source>%1 is still stopping: Docker had not finished after %2 seconds</source>
        <translation>
            <numerusform>%1 はまだ停止処理中です。%2 秒待っても Docker の処理が終わりませんでした</numerusform>
        </translation>
    </message>
    <message>
        <source>not a regular file</source>
        <translation>通常のファイルではありません</translation>
    </message>
    <message numerus="yes">
        <source>too large: %1 bytes, limit %2</source>
        <translation>
            <numerusform>大きすぎます: %1 バイト (上限 %2)</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>too large: over %1 bytes</source>
        <translation>
            <numerusform>大きすぎます: %1 バイトを超えています</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 is not a JSON value</source>
        <translation>%1 は JSON の値ではありません</translation>
    </message>
    <message>
        <source>%1: cannot be examined (%2)</source>
        <translation>%1: 調べられません (%2)</translation>
    </message>
    <message>
        <source>%1: is a symlink; refusing to replace it</source>
        <translation>%1: シンボリックリンクのため、置き換えません</translation>
    </message>
    <message>
        <source>%1: is not a regular file; refusing to replace it</source>
        <translation>%1: 通常のファイルではないため、置き換えません</translation>
    </message>
    <message numerus="yes">
        <source>%1: too large to write: %2 bytes, limit %3; not written</source>
        <translation>
            <numerusform>%1: 大きすぎるため書き込みませんでした: %2 バイト (上限 %3)</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: cannot be created (%2)</source>
        <translation>%1: 作成できません (%2)</translation>
    </message>
    <message>
        <source>%1: could not be written (%2)</source>
        <translation>%1: 書き込めませんでした (%2)</translation>
    </message>
    <message>
        <source>%1: written, but the directory entry could not be made durable (%2)</source>
        <translation>%1: 書き込みましたが、ディスクへの記録を確定できませんでした (%2)</translation>
    </message>
    <message>
        <source>a process that cannot be inspected</source>
        <translation>調べることのできないプロセス</translation>
    </message>
    <message>
        <source>process %1, whose program could not be read</source>
        <translation>プロセス %1 (プログラムは読み取れませんでした)</translation>
    </message>
    <message>
        <source>%1 (PID %2)</source>
        <translation>%1 (PID %2)</translation>
    </message>
    <message>
        <source>%1: %2</source>
        <translation>%1: %2</translation>
    </message>
    <message>
        <source>could not start %1: %2</source>
        <translation>%1 を起動できませんでした: %2</translation>
    </message>
    <message>
        <source>could not restart %1: %2</source>
        <translation>%1 を再起動できませんでした: %2</translation>
    </message>
    <message>
        <source>could not stop %1: %2</source>
        <translation>%1 を停止できませんでした: %2</translation>
    </message>
    <message>
        <source>%1: port %2 is in use by %3 — free it, or change this project&apos;s port</source>
        <translation>%1: ポート %2 は %3 が使用中です。ポートを空けるか、このプロジェクトのポートを変更してください</translation>
    </message>
    <message>
        <source>%1: %2 is in use by %3 — free it, or change this project&apos;s socket</source>
        <translation>%1: %2 は %3 が使用中です。ソケットを空けるか、このプロジェクトのソケットを変更してください</translation>
    </message>
    <message>
        <source>%1 was not started: its start command cannot be used, because %2 — change it with Start command… in its menu</source>
        <translation>%1 を起動しませんでした。起動コマンドを使用できません (%2)。メニューの「起動コマンド…」で変更してください</translation>
    </message>
    <message>
        <source>%1 has no launcher recorded — run Rescan first</source>
        <translation>%1 の起動ファイルが記録されていません。先に「再スキャン」を実行してください</translation>
    </message>
    <message>
        <source>the port probe failed: %1: %2</source>
        <translation>ポートの確認に失敗しました: %1: %2</translation>
    </message>
    <message>
        <source>a later Stop took its place</source>
        <translation>後から行われた停止操作が優先されました</translation>
    </message>
    <message>
        <source>could not read %1 to check it belongs to this project</source>
        <translation>%1 を読み取れず、このプロジェクトのものか確認できませんでした</translation>
    </message>
    <message>
        <source>the server runs inside %1, whose unit file, folder and command all lie outside this project, so it was left alone</source>
        <translation>サーバーは %1 の中で動作していますが、そのユニットファイル、フォルダー、コマンドがすべてこのプロジェクトの外にあるため、何もしませんでした</translation>
    </message>
    <message>
        <source>%1 is still in use, so part of the server may still be running</source>
        <translation>%1 がまだ使用中です。サーバーの一部がまだ動作している可能性があります</translation>
    </message>
    <message>
        <source>port %1 is still in use, so part of the server may still be running</source>
        <translation>ポート %1 がまだ使用中です。サーバーの一部がまだ動作している可能性があります</translation>
    </message>
    <message numerus="yes">
        <source>process(es) %1 could not be signalled</source>
        <translation>
            <numerusform>プロセス %1 にシグナルを送れませんでした</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>process(es) %1 were still running afterwards</source>
        <translation>
            <numerusform>プロセス %1 は、停止後もまだ動作していました</numerusform>
        </translation>
    </message>
    <message>
        <source>Port status cannot be read right now.</source>
        <translation>現在、ポートの状態を読み取れません。</translation>
    </message>
    <message>
        <source>Port status has not been read yet. Try again in a moment.</source>
        <translation>ポートの状態をまだ読み取っていません。しばらくしてからもう一度お試しください。</translation>
    </message>
    <message>
        <source>Nothing is listening on port %1.</source>
        <translation>ポート %1 は使われていません。</translation>
    </message>
    <message>
        <source>Port %1 is in use on a network address other than localhost, by a process this app does not identify.</source>
        <translation>ポート %1 は、localhost 以外のネットワークアドレスで使用中です。使用しているプロセスは、このアプリでは特定できません。</translation>
    </message>
    <message>
        <source>Port %1 is in use by %2, the server of %3.</source>
        <translation>ポート %1 は %2 (%3 のサーバー) が使用中です。</translation>
    </message>
    <message>
        <source>Port %1 is in use by %2.</source>
        <translation>ポート %1 は %2 が使用中です。</translation>
    </message>
    <message>
        <source>%1: socket %2 is claimed by %3 — change one of their sockets first</source>
        <translation>%1: ソケット %2 は %3 に割り当てられています。先にどちらかのソケットを変更してください</translation>
    </message>
    <message>
        <source>%1: port %2 is claimed by %3 — change one of their ports first</source>
        <translation>%1: ポート %2 は %3 に割り当てられています。先にどちらかのポートを変更してください</translation>
    </message>
    <message>
        <source>cannot start %1: nothing to start it with</source>
        <translation>%1 を起動できません: 起動する方法がありません</translation>
    </message>
    <message>
        <source>%1 %2</source>
        <translation>%1 %2</translation>
    </message>
    <message>
        <source>%1 was not started at login: its launcher is new or has changed — press Start to see it</source>
        <translation>%1 はログイン時に起動しませんでした。起動ファイルが新しいか、変更されています。「起動」を押すと内容を確認できます</translation>
    </message>
    <message>
        <source>cannot stop %1: nothing is supervising it</source>
        <translation>%1 を停止できません: このアプリの管理下にありません</translation>
    </message>
    <message>
        <source>cannot stop %1: it is no longer listed</source>
        <translation>%1 を停止できません: すでに一覧にありません</translation>
    </message>
    <message>
        <source>%1 was not stopped: it changed after Stop all asked</source>
        <translation>%1 を停止しませんでした: 「すべて停止」の確認後に状態が変わりました</translation>
    </message>
    <message>
        <source>cannot run a command for %1</source>
        <translation>%1 のコマンドを実行できません</translation>
    </message>
    <message>
        <source>%1: that menu entry is not a command</source>
        <translation>%1: このメニュー項目はコマンドではありません</translation>
    </message>
    <message>
        <source>%1 is already running a command</source>
        <translation>%1 はすでにコマンドを実行中です</translation>
    </message>
    <message>
        <source>%1: %2 failed to start: %3</source>
        <translation>%1: %2 を開始できませんでした: %3</translation>
    </message>
    <message>
        <source>no trust store is open, so nothing was withdrawn</source>
        <translation>許可の記録が開かれていないため、何も取り消しませんでした</translation>
    </message>
    <message>
        <source>the socket table cannot be read right now, so the server holding %1&apos;s socket could not be checked again — nothing was done; try again</source>
        <translation>現在ソケットの一覧を読み取れず、%1 のソケットを使用しているサーバーを再確認できませんでした。何も行っていません。もう一度お試しください</translation>
    </message>
    <message>
        <source>the port table cannot be read right now, so the server holding %1&apos;s port could not be checked again — nothing was done; try again</source>
        <translation>現在ポートの一覧を読み取れず、%1 のポートを使用しているサーバーを再確認できませんでした。何も行っていません。もう一度お試しください</translation>
    </message>
    <message>
        <source>the server holding %1&apos;s socket changed while you were deciding — nothing was done; try again</source>
        <translation>確認している間に、%1 のソケットを使用しているサーバーが変わりました。何も行っていません。もう一度お試しください</translation>
    </message>
    <message>
        <source>the server holding %1&apos;s port changed while you were deciding — nothing was done; try again</source>
        <translation>確認している間に、%1 のポートを使用しているサーバーが変わりました。何も行っていません。もう一度お試しください</translation>
    </message>
    <message>
        <source>%1 had already stopped</source>
        <translation>%1 はすでに停止していました</translation>
    </message>
    <message>
        <source>%1 was not started by this manager and is not a systemd user service, so it cannot be stopped from here</source>
        <translation>%1 はこのアプリが起動したものでも systemd のユーザーサービスでもないため、ここからは停止できません</translation>
    </message>
    <message>
        <source>%1 has stopped, but its start command was not run: %2 still listens for its service, so the next connection starts the service again</source>
        <translation>%1 は停止しましたが、起動コマンドは実行していません。%2 がそのサービスへの接続を引き続き待ち受けているため、次に接続があるとサービスが再び起動します</translation>
    </message>
    <message>
        <source>%1 has stopped, but %2 still listens for it, so the next connection starts it again</source>
        <translation>%1 は停止しましたが、%2 が引き続き待ち受けているため、次に接続があると再び起動します</translation>
    </message>
    <message>
        <source>%1 did not stay up: its service is failed</source>
        <translation>%1 は起動後に終了しました: サービスは失敗状態 (failed) です</translation>
    </message>
    <message>
        <source>%1 did not stay up: its service is inactive</source>
        <translation>%1 は起動後に終了しました: サービスは停止状態 (inactive) です</translation>
    </message>
    <message>
        <source>statuses could not be updated: %1</source>
        <translation>状態を更新できませんでした: %1</translation>
    </message>
    <message>
        <source>statuses are updating again</source>
        <translation>状態の更新が再開しました</translation>
    </message>
    <message>
        <source>port status is readable again</source>
        <translation>ポートの状態を再び読み取れるようになりました</translation>
    </message>
    <message>
        <source>it is already being started</source>
        <translation>すでに起動中です</translation>
    </message>
    <message>
        <source>%1. %2</source>
        <translation>%1。%2</translation>
    </message>
    <message>
        <source>%1 did not stay up: its log says why</source>
        <translation>%1 は起動後に終了しました。原因はログで確認できます</translation>
    </message>
    <message>
        <source>port status unavailable: %1</source>
        <translation>ポートの状態を取得できません: %1</translation>
    </message>
    <message>
        <source>this manager&apos;s own processes cannot be inspected (%1)</source>
        <translation>このアプリ自身のプロセスを調べられません (%1)</translation>
    </message>
    <message>
        <source>its processes cannot be inspected (%1)</source>
        <translation>プロセスを調べられません (%1)</translation>
    </message>
    <message>
        <source>process %1 is part of the system or of your login session, which this manager never stops</source>
        <translation>プロセス %1 はシステムまたはログインセッションの一部です。このアプリがこれを停止することはありません</translation>
    </message>
    <message>
        <source>the set includes this manager itself</source>
        <translation>対象にこのアプリ自身が含まれています</translation>
    </message>
    <message>
        <source>process %1 cannot be inspected (%2)</source>
        <translation>プロセス %1 を調べられません (%2)</translation>
    </message>
    <message>
        <source>the server has already stopped</source>
        <translation>サーバーはすでに停止しています</translation>
    </message>
    <message>
        <source>refusing to read %1: not a Compose name</source>
        <translation>%1 は Compose のファイル名ではないため、読み取りません</translation>
    </message>
    <message>
        <source>the project list could not be read, so its backup was restored; the file that could not be read was kept beside it</source>
        <translation>プロジェクト一覧を読み取れなかったため、バックアップから復元しました。読み取れなかったファイルは同じ場所に残してあります</translation>
    </message>
    <message>
        <source>there is no writable configuration directory</source>
        <translation>書き込みできる設定フォルダーがありません</translation>
    </message>
    <message>
        <source>refusing to overwrite the settings file with defaults: %1</source>
        <translation>設定ファイルをデフォルト値で上書きしません: %1</translation>
    </message>
    <message>
        <source>The theme you chose could not be used, so %1 is shown.</source>
        <translation>選択したテーマを使用できないため、%1 で表示しています。</translation>
    </message>
    <message>
        <source>Choose another under Settings &gt; Theme, or import it again.</source>
        <translation>「設定 &gt; テーマ」で別のテーマを選ぶか、もう一度インポートしてください。</translation>
    </message>
    <message>
        <source>Choose another under Settings &gt; Theme.</source>
        <translation>「設定 &gt; テーマ」で別のテーマを選んでください。</translation>
    </message>
    <message>
        <source>%1 %2 %3</source>
        <translation>%1 %2 %3</translation>
    </message>
    <message>
        <source>The theme file “%1” is not used: %2</source>
        <translation>テーマファイル「%1」は使用しません: %2</translation>
    </message>
    <message numerus="yes">
        <source>There are %1 theme files, and the app reads only %2. Remove some under Settings &gt; Theme &gt; Remove a theme, then start the app again.</source>
        <translation>
            <numerusform>テーマファイルが %1 個ありますが、このアプリが読み取るのは %2 個までです。「設定 &gt; テーマ &gt; テーマを削除」でいくつか削除してから、アプリを起動し直してください。</numerusform>
        </translation>
    </message>
    <message>
        <source>there is no folder to keep it in</source>
        <translation>保存先のフォルダーがありません</translation>
    </message>
    <message>
        <source>%1 is the project list or its backup. Choose another file.</source>
        <translation>%1 はプロジェクト一覧またはそのバックアップです。別のファイルを選んでください。</translation>
    </message>
    <message>
        <source>an internal error, recorded in the log</source>
        <translation>内部エラー (ログに記録しました)</translation>
    </message>
    <message>
        <source>a rescan began while the question was open; nothing was imported</source>
        <translation>確認画面を開いている間に再スキャンが始まったため、何もインポートしませんでした</translation>
    </message>
    <message>
        <source>[Errno %1] %2</source>
        <translation>[Errno %1] %2</translation>
    </message>
    <message>
        <source>[Errno %1] %2: %3</source>
        <translation>[Errno %1] %2: %3</translation>
    </message>
    <message>
        <source>%1; %2</source>
        <translation>%1。%2</translation>
    </message>
    <message>
        <source>could not read the socket table: %1: %2</source>
        <translation>ソケットの一覧を読み取れませんでした: %1: %2</translation>
    </message>
    <message numerus="yes">
        <source>not exporting %1 scan folders; a profile holds at most %2</source>
        <translation>
            <numerusform>スキャンするフォルダー %1 個をエクスポートしません。プロファイルに保存できるのは %2 個までです</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: %2 is not an object</source>
        <translation>%1: %2 はオブジェクトではありません</translation>
    </message>
    <message>
        <source>%1: holds keys this version does not carry (%2)</source>
        <translation>%1: このバージョンが扱わないキーが含まれています (%2)</translation>
    </message>
    <message>
        <source>%1: %2 is not a list of strings</source>
        <translation>%1: %2 は文字列のリストではありません</translation>
    </message>
    <message numerus="yes">
        <source>%1: holds %2 folders, more than %3</source>
        <translation>
            <numerusform>%1: フォルダーが %2 個あり、上限の %3 個を超えています</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: %2 is not an absolute path</source>
        <translation>%1: %2 は絶対パスではありません</translation>
    </message>
    <message>
        <source>the %1 unit</source>
        <extracomment>Where a port number was read, as in &quot;From the site.service unit&quot;.</extracomment>
        <translation>ユニット %1</translation>
    </message>
    <message>
        <source>a quotation mark is not closed</source>
        <translation>引用符が閉じられていません</translation>
    </message>
    <message>
        <source>it ends in a backslash</source>
        <translation>末尾がバックスラッシュになっています</translation>
    </message>
    <message>
        <source>it cannot be read (%1)</source>
        <translation>読み取れません (%1)</translation>
    </message>
    <message>
        <source>it is empty</source>
        <translation>空です</translation>
    </message>
    <message>
        <source>cannot locate a home directory (%1)</source>
        <translation>ホームディレクトリが見つかりません (%1)</translation>
    </message>
    <message>
        <source>%1: %2 %3 is not an integer %4-%5</source>
        <translation>%1: %2 %3 は %4～%5 の整数ではありません</translation>
    </message>
    <message>
        <source>%1: %2 %3 is not a string</source>
        <translation>%1: %2 %3 は文字列ではありません</translation>
    </message>
    <message>
        <source>%1: %2 %3 holds an unpaired surrogate</source>
        <translation>%1: %2 %3 に不正なサロゲート文字が含まれています</translation>
    </message>
    <message>
        <source>%1: %2 %3 is not true or false</source>
        <translation>%1: %2 %3 は true でも false でもありません</translation>
    </message>
    <message>
        <source>%1: health_path %2 is not a page starting with / and holding only URL path characters</source>
        <translation>%1: health_path %2 は、/ で始まり URL のパスに使える文字だけでできたページではありません</translation>
    </message>
    <message numerus="yes">
        <source>%1: socket_path %2 is not a path starting with / of at most %3 bytes with no control characters</source>
        <translation>
            <numerusform>%1: socket_path %2 は、/ で始まり制御文字を含まない %3 バイト以内のパスではありません</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: kind %2 is not a string</source>
        <translation>%1: kind %2 は文字列ではありません</translation>
    </message>
    <message>
        <source>%1: kind %2 is not one of %3</source>
        <translation>%1: kind %2 は %3 のいずれでもありません</translation>
    </message>
    <message>
        <source>%1: argv %2 is not a list of strings</source>
        <translation>%1: argv %2 は文字列のリストではありません</translation>
    </message>
    <message>
        <source>%1: argv %2 holds an unpaired surrogate</source>
        <translation>%1: argv %2 に不正なサロゲート文字が含まれています</translation>
    </message>
    <message>
        <source>%1: actions %2 is not a list</source>
        <translation>%1: actions %2 はリストではありません</translation>
    </message>
    <message>
        <source>%1: actions %2 could not be re-serialised</source>
        <translation>%1: actions %2 を保存用の形式に戻せませんでした</translation>
    </message>
    <message>
        <source>is not an object holding exactly port, rule and source</source>
        <extracomment>Goes after a project and one of its fields, as in &quot;blog: port_from is not an object holding exactly port, rule and source&quot;.</extracomment>
        <translation>は、port、rule、source だけを持つオブジェクトではありません</translation>
    </message>
    <message>
        <source>port %1 is not an integer %2-%3</source>
        <extracomment>Goes after a project and one of its fields, as in &quot;blog: port_from port 0 is not an integer 1-65535&quot;.</extracomment>
        <translation>の port %1 は %2～%3 の整数ではありません</translation>
    </message>
    <message>
        <source>rule %1 is not a known rule</source>
        <extracomment>Goes after a project and one of its fields, as in &quot;blog: port_from rule &apos;x&apos; is not a known rule&quot;.</extracomment>
        <translation>の rule %1 は不明な規則です</translation>
    </message>
    <message numerus="yes">
        <source>source %1 is not text of 1-%2 characters</source>
        <extracomment>Goes after a project and one of its fields, as in &quot;blog: port_from source &apos;&apos; is not text of 1-120 characters&quot;.</extracomment>
        <translation>
            <numerusform>の source %1 は 1～%2 文字の文字列ではありません</numerusform>
        </translation>
    </message>
    <message>
        <source>names port %1, not the stored port</source>
        <extracomment>Goes after a project and one of its fields, as in &quot;blog: port_from names port 8000, not the stored port&quot;.</extracomment>
        <translation>のポート %1 は、保存されているポートと異なります</translation>
    </message>
    <message>
        <source>%1: port_from %2</source>
        <extracomment>%1 is a project&apos;s name, and %2 a sentence without its start, such as &quot;names port 8000, not the stored port&quot;. port_from is the name of a field in a file: leave it as it is.</extracomment>
        <translation>%1: port_from %2</translation>
    </message>
    <message>
        <source>%1: port_conflicts is not an array</source>
        <translation>%1: port_conflicts は配列ではありません</translation>
    </message>
    <message numerus="yes">
        <source>%1: port_conflicts holds more than %2 entries</source>
        <translation>
            <numerusform>%1: port_conflicts の項目が %2 個を超えています</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: port_conflicts is set without port_from</source>
        <translation>%1: port_from がないのに port_conflicts が設定されています</translation>
    </message>
    <message>
        <source>%1: port_conflicts entry %2</source>
        <extracomment>%1 is a project&apos;s name, and %2 a sentence without its start, such as &quot;rule &apos;x&apos; is not a known rule&quot;. port_conflicts is the name of a field in a file: leave it as it is.</extracomment>
        <translation>%1: port_conflicts の項目%2</translation>
    </message>
    <message>
        <source>%1: port_conflicts repeats the stored port</source>
        <translation>%1: port_conflicts に、保存されているポートと同じものがあります</translation>
    </message>
    <message>
        <source>%1: unrecognised keys could not be kept (%2)</source>
        <translation>%1: 不明なキーを保持できませんでした (%2)</translation>
    </message>
    <message>
        <source>%1: added %2 is not an RFC 3339 instant</source>
        <translation>%1: added %2 は RFC 3339 の日時ではありません</translation>
    </message>
    <message>
        <source>%1: added %2 has no time-zone offset, so it denotes no instant</source>
        <translation>%1: added %2 にタイムゾーンの指定がないため、時刻を特定できません</translation>
    </message>
    <message>
        <source>%1: cannot be read (%2)</source>
        <translation>%1: 読み取れません (%2)</translation>
    </message>
    <message>
        <source>%1: not valid UTF-8 (%2)</source>
        <translation>%1: 有効な UTF-8 ではありません (%2)</translation>
    </message>
    <message>
        <source>%1: not valid JSON (%2)</source>
        <translation>%1: 有効な JSON ではありません (%2)</translation>
    </message>
    <message>
        <source>%1: top level is %2, not an object</source>
        <translation>%1: 最上位がオブジェクトではなく %2 です</translation>
    </message>
    <message>
        <source>%1: cannot be parsed (%2: %3)</source>
        <translation>%1: 解析できません (%2: %3)</translation>
    </message>
    <message>
        <source>%1: does not exist yet</source>
        <translation>%1: まだ存在しません</translation>
    </message>
    <message>
        <source>%1: schema_version %2 is not %3; it was written by a newer version of this app, so it is left alone</source>
        <translation>%1: schema_version %2 は %3 ではありません。このアプリの新しいバージョンで書き込まれたファイルのため、変更しません</translation>
    </message>
    <message>
        <source>%1: schema_version %2 is not %3; refusing to guess at its contents</source>
        <translation>%1: schema_version %2 は %3 ではありません。内容を推測して読み取ることはしません</translation>
    </message>
    <message>
        <source>%1: &apos;projects&apos; is %2, not a list</source>
        <translation>%1: &apos;projects&apos; がリストではなく %2 です</translation>
    </message>
    <message numerus="yes">
        <source>and %1 more problem(s) in this file, not shown</source>
        <translation>
            <numerusform>このファイルには、ほかにも表示していない問題が %1 件あります</numerusform>
        </translation>
    </message>
    <message>
        <source>unrecognised top-level keys could not be kept (%1)</source>
        <translation>最上位の不明なキーを保持できませんでした (%1)</translation>
    </message>
    <message numerus="yes">
        <source>%1 project(s) past the first %2 were not loaded</source>
        <translation>
            <numerusform>先頭の %2 件を超える %1 件のプロジェクトは読み込みませんでした</numerusform>
        </translation>
    </message>
    <message>
        <source>&quot;projects&quot; is in the file twice; only the last list was read</source>
        <translation>&quot;projects&quot; がファイルに 2 回あります。最後のリストだけを読み取りました</translation>
    </message>
    <message>
        <source>duplicate key %1; the last value was used</source>
        <translation>キー %1 が重複しています。最後の値を使用しました</translation>
    </message>
    <message>
        <source>projects[%1]: not an object, skipped</source>
        <translation>projects[%1]: オブジェクトではないため、スキップしました</translation>
    </message>
    <message>
        <source>projects[%1]: &apos;name&apos; must be a non-empty string</source>
        <translation>projects[%1]: &apos;name&apos; は空でない文字列にしてください</translation>
    </message>
    <message>
        <source>projects[%1]: &apos;name&apos; holds an unpaired surrogate</source>
        <translation>projects[%1]: &apos;name&apos; に不正なサロゲート文字が含まれています</translation>
    </message>
    <message>
        <source>%1: &apos;path&apos; must be a non-empty string</source>
        <translation>%1: &apos;path&apos; は空でない文字列にしてください</translation>
    </message>
    <message>
        <source>%1: path %2 holds an unpaired surrogate</source>
        <translation>%1: パス %2 に不正なサロゲート文字が含まれています</translation>
    </message>
    <message>
        <source>%1: path %2 contains a NUL byte</source>
        <translation>%1: パス %2 に NUL バイトが含まれています</translation>
    </message>
    <message>
        <source>%1: path %2 is not absolute</source>
        <translation>%1: パス %2 は絶対パスではありません</translation>
    </message>
    <message>
        <source>%1: path %2 must not begin with &apos;//&apos;</source>
        <translation>%1: パス %2 は &apos;//&apos; で始めることができません</translation>
    </message>
    <message>
        <source>%1: path %2 must not contain &apos;..&apos;</source>
        <translation>%1: パス %2 に &apos;..&apos; を含めることはできません</translation>
    </message>
    <message>
        <source>%1: path %2 is already registered</source>
        <translation>%1: パス %2 はすでに登録されています</translation>
    </message>
    <message numerus="yes">
        <source>%1 records, over the %2 limit</source>
        <translation>
            <numerusform>%1 件のレコードがあり、上限の %2 件を超えています</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: cannot be serialised (%2: %3)</source>
        <translation>%1: 保存用の形式に変換できません (%2: %3)</translation>
    </message>
    <message numerus="yes">
        <source>%1: would be %2 bytes, over the %3 limit; not written</source>
        <translation>
            <numerusform>%1: %2 バイトになり、上限の %3 バイトを超えるため、書き込みませんでした</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: not writing over a registry that could not be loaded (%2)</source>
        <translation>%1: 読み込めなかったプロジェクト一覧には上書きしません (%2)</translation>
    </message>
    <message>
        <source>%1: not writing; the load that would license it was read from %2</source>
        <translation>%1: 書き込みません。元になる一覧は %2 から読み取ったものです</translation>
    </message>
    <message numerus="yes">
        <source>%1: not writing; %2 row(s) were refused at load and would be deleted by a write</source>
        <translation>
            <numerusform>%1: 書き込みません。読み込み時に %2 行を受け付けなかったため、書き込むとその行が削除されてしまいます</numerusform>
        </translation>
    </message>
    <message>
        <source>the list was changed outside the app since it was read; that version is kept as %1</source>
        <translation>一覧を読み取った後に、アプリの外で変更されました。変更されたファイルは %1 として残してあります</translation>
    </message>
    <message>
        <source>%1: not writing; could not check whether it was changed outside the app (%2)</source>
        <translation>%1: 書き込みません。アプリの外で変更されたかどうかを確認できませんでした (%2)</translation>
    </message>
    <message>
        <source>%1: not writing; it was changed outside the app and that version could not be kept (%2)</source>
        <translation>%1: 書き込みません。アプリの外で変更されていますが、そのファイルを残しておけませんでした (%2)</translation>
    </message>
    <message>
        <source>%1: not writing; its backup could not be saved (%2)</source>
        <translation>%1: 書き込みません。バックアップを保存できませんでした (%2)</translation>
    </message>
    <message>
        <source>%1: its backup could not be read (%2)</source>
        <translation>%1: バックアップを読み取れませんでした (%2)</translation>
    </message>
    <message>
        <source>the damaged file is kept as %1 (%2)</source>
        <translation>破損したファイルは %1 として残してあります (%2)</translation>
    </message>
    <message>
        <source>%1: the backup could not be restored (%2)</source>
        <translation>%1: バックアップを復元できませんでした (%2)</translation>
    </message>
    <message>
        <source>the restored list was written, but its safety on disk could not be confirmed</source>
        <translation>復元した一覧を書き込みましたが、ディスクに確実に保存されたかは確認できませんでした</translation>
    </message>
    <message numerus="yes">
        <source>and %1 more merge note(s), not shown</source>
        <translation>
            <numerusform>統合に関する注意が、ほかに %1 件あります (表示していません)</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: there are no projects to export</source>
        <translation>%1: エクスポートするプロジェクトがありません</translation>
    </message>
    <message>
        <source>%1: not exporting a profile from a registry that could not be loaded (%2)</source>
        <translation>%1: プロジェクト一覧を読み込めなかったため、プロファイルをエクスポートしません (%2)</translation>
    </message>
    <message>
        <source>%1: not exporting over the project list or its backup; choose another file</source>
        <translation>%1: プロジェクト一覧やそのバックアップには上書きエクスポートできません。別のファイルを選んでください</translation>
    </message>
    <message>
        <source>%1: not exporting; the stored value of %2 was refused at load, and a profile carrying it would erase a good one when imported</source>
        <translation>%1: エクスポートしません。%2 の保存値を読み込み時に受け付けなかったため、このプロファイルをインポートすると正しい値が消えてしまいます</translation>
    </message>
    <message>
        <source>%1: not exporting; the stored value of %2 was refused at load, and a profile carrying it would erase a good one when imported. Set it again on its project; to leave it empty, set it to anything and then clear it</source>
        <translation>%1: エクスポートしません。%2 の保存値を読み込み時に受け付けなかったため、このプロファイルをインポートすると正しい値が消えてしまいます。該当するプロジェクトで設定し直してください。空のままにするには、何か値を設定してから消去してください</translation>
    </message>
    <message numerus="yes">
        <source>%1: not exporting; %2 row(s) were refused at load and the profile would be incomplete</source>
        <translation>
            <numerusform>%1: エクスポートしません。読み込み時に %2 行を受け付けなかったため、プロファイルが不完全になります</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>and %1 more file(s) and hidden folder(s), not shown</source>
        <translation>
            <numerusform>ほかにファイルと隠しフォルダーが %1 個あります (表示していません)</numerusform>
        </translation>
    </message>
    <message>
        <source>not an absolute path</source>
        <translation>絶対パスではありません</translation>
    </message>
    <message numerus="yes">
        <source>%1: a line over %2 characters was cut short</source>
        <translation>
            <numerusform>%1: %2 文字を超える行を途中で切り詰めました</numerusform>
        </translation>
    </message>
    <message>
        <source>hop target %1 contains a NUL byte</source>
        <translation>呼び出し先 %1 に NUL バイトが含まれています</translation>
    </message>
    <message>
        <source>hop target %1 cannot be resolved</source>
        <translation>呼び出し先 %1 の場所を特定できません</translation>
    </message>
    <message>
        <source>hop target %1 is outside the project</source>
        <translation>呼び出し先 %1 はプロジェクトの外にあります</translation>
    </message>
    <message>
        <source>hop target %1 is under an excluded directory</source>
        <translation>呼び出し先 %1 は除外フォルダーの中にあります</translation>
    </message>
    <message numerus="yes">
        <source>hop target %1 is more than %2 deep</source>
        <translation>
            <numerusform>呼び出し先 %1 は %2 階層より深い場所にあります</numerusform>
        </translation>
    </message>
    <message>
        <source>hop target %1 is the launcher itself</source>
        <translation>呼び出し先 %1 は起動ファイル自身です</translation>
    </message>
    <message>
        <source>hop target %1 is a symlink</source>
        <translation>呼び出し先 %1 はシンボリックリンクです</translation>
    </message>
    <message>
        <source>hop target %1 cannot be examined (%2)</source>
        <translation>呼び出し先 %1 を調べられません (%2)</translation>
    </message>
    <message numerus="yes">
        <source>%1: %2 more import hop(s) refused</source>
        <translation>
            <numerusform>%1: ほかに %2 件のインポート先を受け付けませんでした</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1: stopped following imports after %2 files</source>
        <translation>
            <numerusform>%1: %2 個のファイルを読んだところで、インポートをたどるのをやめました</numerusform>
        </translation>
    </message>
    <message>
        <source>systemctl produced no usable JSON (%1)</source>
        <translation>systemctl から使用できる JSON が得られませんでした (%1)</translation>
    </message>
    <message>
        <source>systemctl&apos;s unit list is not a list</source>
        <translation>systemctl のユニット一覧がリストではありません</translation>
    </message>
    <message>
        <source>systemctl failed (%1: %2)</source>
        <translation>systemctl が失敗しました (%1: %2)</translation>
    </message>
    <message>
        <source>systemctl is unavailable (%1); no unit is bound</source>
        <translation>systemctl を使用できません (%1)。ユニットはプロジェクトに関連付けられません</translation>
    </message>
    <message>
        <source>%1: unit %2 is not a usable unit name</source>
        <translation>%1: ユニット %2 は使用できるユニット名ではありません</translation>
    </message>
    <message>
        <source>%1: unit %2 is masked</source>
        <translation>%1: ユニット %2 はマスクされています</translation>
    </message>
    <message>
        <source>%1: unit %2 is not bound to this directory</source>
        <translation>%1: ユニット %2 はこのフォルダーに関連付けられていません</translation>
    </message>
    <message>
        <source>%1: %2 cannot be read (%3)</source>
        <translation>%1: %2 を読み取れません (%3)</translation>
    </message>
    <message>
        <source>%1: %2 is not executable</source>
        <translation>%1: %2 に実行権限がありません</translation>
    </message>
    <message>
        <source>%1: %2 cannot be parsed (%3)</source>
        <translation>%1: %2 を解析できません (%3)</translation>
    </message>
    <message>
        <source>%1: %2&apos;s top level is not an object</source>
        <translation>%1: %2 の最上位がオブジェクトではありません</translation>
    </message>
    <message>
        <source>%1: package.json has no &apos;scripts&apos; object</source>
        <translation>%1: package.json に &apos;scripts&apos; オブジェクトがありません</translation>
    </message>
    <message>
        <source>%1: package.json has no usable &apos;dev&apos; or &apos;start&apos; script</source>
        <translation>%1: package.json に使用できる &apos;dev&apos; または &apos;start&apos; スクリプトがありません</translation>
    </message>
    <message>
        <source>%1: package.json&apos;s %2 is not an object</source>
        <translation>%1: package.json の %2 がオブジェクトではありません</translation>
    </message>
    <message numerus="yes">
        <source>%1: package.json&apos;s %2 script is over %3 characters and was cut short</source>
        <translation>
            <numerusform>%1: package.json の %2 スクリプトが %3 文字を超えているため、途中で切り詰めました</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: %2 is not a regular file</source>
        <translation>%1: %2 は通常のファイルではありません</translation>
    </message>
    <message numerus="yes">
        <source>%1: holds more than %2 entries; the rest were not examined</source>
        <translation>
            <numerusform>%1: 項目が %2 個を超えています。残りは調べていません</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: cannot be listed (%2)</source>
        <translation>%1: 内容を一覧表示できません (%2)</translation>
    </message>
    <message>
        <source>%1: bin/rails is not executable</source>
        <translation>%1: bin/rails に実行権限がありません</translation>
    </message>
    <message numerus="yes">
        <source>%1: holds %2 project files; set a Start command</source>
        <translation>
            <numerusform>%1: プロジェクトファイルが %2 個あります。起動コマンドを設定してください</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: the project file&apos;s name cannot be used</source>
        <translation>%1: プロジェクトファイルの名前を使用できません</translation>
    </message>
    <message numerus="yes">
        <source>%1: only %2 of its %3 Go files were read</source>
        <translation>
            <numerusform>%1: %3 個の Go ファイルのうち、%2 個だけを読み取りました</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: its Go files are too long to read in full</source>
        <translation>%1: Go ファイルが長すぎるため、最後まで読み取れません</translation>
    </message>
    <message>
        <source>%1: composer.json&apos;s %2 script serves no regular file of the project</source>
        <translation>%1: composer.json の %2 スクリプトは、プロジェクト内の通常のファイルを使っていません</translation>
    </message>
    <message>
        <source>%1: %2 uses extends, include, &lt;&lt; or a one-line map, which this app does not read, and no other service in it is a web server</source>
        <translation>%1: %2 では、このアプリが読み取れない extends、include、&lt;&lt;、または 1 行で書かれたマップが使われており、ほかに Web サーバーのサービスがありません</translation>
    </message>
    <message>
        <source>%1: the web server in %2 has a profiles key, so docker compose up alone does not start it</source>
        <translation>%1: %2 の Web サーバーに profiles キーがあるため、docker compose up だけでは起動しません</translation>
    </message>
    <message>
        <source>%1: %2 puts a service on this computer&apos;s own network (network_mode: host), so Docker does not say which port it uses</source>
        <translation>%1: %2 のサービスがこのコンピューターのネットワークを直接使う設定 (network_mode: host) のため、Docker からは使用ポートがわかりません</translation>
    </message>
    <message>
        <source>%1: %2 may give its port by extends, include, an alias, an x- key or no services key, which this app does not read, so its port is not known</source>
        <translation>%1: %2 では、このアプリが読み取れない方法 (extends、include、エイリアス、x- キー、services キーなし) でポートが指定されている可能性があり、ポートがわかりません</translation>
    </message>
    <message>
        <source>%1, %2</source>
        <translation>%1、%2</translation>
    </message>
    <message>
        <source>%1 from %2</source>
        <translation>%1 (%2)</translation>
    </message>
    <message>
        <source>%1: port sources disagree; using %2 from %3, also %4</source>
        <translation>%1: ポートの情報が一致していません。%3 の %2 を使用します。ほかの候補: %4</translation>
    </message>
    <message numerus="yes">
        <source>and %1 more problem(s), not shown</source>
        <translation>
            <numerusform>ほかに %1 件の問題があります (表示していません)</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: is a symlink, refused</source>
        <translation>%1: シンボリックリンクのため、受け付けません</translation>
    </message>
    <message>
        <source>%1: is not a directory</source>
        <translation>%1: フォルダーではありません</translation>
    </message>
    <message>
        <source>%1: is this application&apos;s own directory</source>
        <translation>%1: このアプリ自身のフォルダーです</translation>
    </message>
    <message>
        <source>%1: already scanned under another root</source>
        <translation>%1: 別のフォルダーの下ですでにスキャンしました</translation>
    </message>
    <message>
        <source>%1: cannot be examined (no answer in time)</source>
        <translation>%1: 調べられません (時間内に応答がありません)</translation>
    </message>
    <message>
        <source>%1: no launcher matched</source>
        <translation>%1: 起動ファイルが見つかりませんでした</translation>
    </message>
    <message>
        <source>a scan root cannot start or end with whitespace, or contain a line break</source>
        <translation>スキャンするフォルダーは、空白で始めたり終えたりできず、改行を含めることもできません</translation>
    </message>
    <message>
        <source>a scan root cannot hold a NUL or text that is not UTF-8</source>
        <translation>スキャンするフォルダーに、NUL や UTF-8 ではない文字を含めることはできません</translation>
    </message>
    <message>
        <source>a scan root must be an absolute path</source>
        <translation>スキャンするフォルダーは絶対パスで指定してください</translation>
    </message>
    <message>
        <source>%1: is not valid UTF-8 (%2)</source>
        <translation>%1: 有効な UTF-8 ではありません (%2)</translation>
    </message>
    <message>
        <source>refusing to drive %1: not a drivable unit name</source>
        <translation>%1 は操作できるユニット名ではないため、操作しません</translation>
    </message>
    <message>
        <source>systemctl is not installed</source>
        <translation>systemctl がインストールされていません</translation>
    </message>
    <message numerus="yes">
        <source>systemctl %1 did not finish within %2 seconds</source>
        <translation>
            <numerusform>systemctl %1 が %2 秒以内に終わりませんでした</numerusform>
        </translation>
    </message>
    <message>
        <source>systemctl %1 failed</source>
        <translation>systemctl %1 が失敗しました</translation>
    </message>
    <message>
        <source>refusing %1: not a drivable unit name</source>
        <translation>%1 は操作できるユニット名ではないため、受け付けません</translation>
    </message>
    <message>
        <source>no folder for systemd drop-ins: %1</source>
        <translation>systemd のドロップインを置くフォルダーがありません: %1</translation>
    </message>
    <message>
        <source>systemd did not read the port setting written to %1; XDG_CONFIG_HOME may differ between this app and your user&apos;s service manager</source>
        <translation>%1 に書き込んだポート設定を systemd が読み取りませんでした。このアプリとユーザーのサービスマネージャーで XDG_CONFIG_HOME が異なる可能性があります</translation>
    </message>
    <message>
        <source>could not remove %1 (%2)</source>
        <translation>%1 を削除できませんでした (%2)</translation>
    </message>
    <message>
        <source>theme: %1 is not a string</source>
        <translation>theme: %1 は文字列ではありません</translation>
    </message>
    <message>
        <source>theme: %1 is not a usable id</source>
        <translation>theme: %1 は使用できる ID ではありません</translation>
    </message>
    <message>
        <source>%1: %2 is outside %3-%4</source>
        <translation>%1: %2 は %3～%4 の範囲外です</translation>
    </message>
    <message>
        <source>%1: %2 is not true or false</source>
        <translation>%1: %2 は true でも false でもありません</translation>
    </message>
    <message>
        <source>update_skip: %1 is not a version such as 0.6.0</source>
        <translation>update_skip: %1 は 0.6.0 のようなバージョンではありません</translation>
    </message>
    <message>
        <source>language: %1 is not a language code such as de or pt_BR</source>
        <translation>language: %1 は de や pt_BR のような言語コードではありません</translation>
    </message>
    <message>
        <source>error_markers: %1 is not a list of strings</source>
        <translation>error_markers: %1 は文字列のリストではありません</translation>
    </message>
    <message>
        <source>error_markers has an entry that cannot be written as UTF-8</source>
        <translation>error_markers に UTF-8 で書き込めない項目があります</translation>
    </message>
    <message numerus="yes">
        <source>error_markers has more than %1 entries</source>
        <translation>
            <numerusform>error_markers の項目が %1 個を超えています</numerusform>
        </translation>
    </message>
    <message>
        <source>error_markers has an empty entry, which would match every line</source>
        <translation>error_markers に空の項目があります。空の項目はすべての行に一致してしまいます</translation>
    </message>
    <message>
        <source>error_markers has an entry with a control character</source>
        <translation>error_markers に制御文字を含む項目があります</translation>
    </message>
    <message numerus="yes">
        <source>error_markers has an entry longer than %1 characters</source>
        <translation>
            <numerusform>error_markers に %1 文字を超える項目があります</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: %2 is not a whole number of pixels</source>
        <translation>%1: %2 は整数のピクセル数ではありません</translation>
    </message>
    <message>
        <source>%1: %2 is not a whole coordinate</source>
        <translation>%1: %2 は整数の座標ではありません</translation>
    </message>
    <message>
        <source>%1: %2 is not a whole percentage</source>
        <translation>%1: %2 は整数のパーセント値ではありません</translation>
    </message>
    <message>
        <source>%1: %2 is not a whole number of milliseconds</source>
        <translation>%1: %2 は整数のミリ秒数ではありません</translation>
    </message>
    <message>
        <source>%1: %2 is not a whole number of mebibytes</source>
        <translation>%1: %2 は整数のメビバイト数ではありません</translation>
    </message>
    <message>
        <source>using the default</source>
        <translation>デフォルトを使用します</translation>
    </message>
    <message>
        <source>text_scale %1 is not one of the offered sizes %2</source>
        <translation>text_scale %1 は、選択できるサイズ %2 のいずれでもありません</translation>
    </message>
    <message>
        <source>using %1</source>
        <translation>%1 を使用します</translation>
    </message>
    <message>
        <source>skipping nothing</source>
        <translation>どのバージョンもスキップしません</translation>
    </message>
    <message>
        <source>%1: schema_version is %2, newer than %3; using defaults and not writing over it</source>
        <translation>%1: schema_version が %2 で、%3 より新しいものです。デフォルトを使用し、このファイルには上書きしません</translation>
    </message>
    <message>
        <source>%1: schema_version is %2, not %3; read as version %3</source>
        <translation>%1: schema_version が %3 ではなく %2 です。バージョン %3 として読み取りました</translation>
    </message>
    <message>
        <source>unrecognised keys could not be kept (%1)</source>
        <translation>不明なキーを保持できませんでした (%1)</translation>
    </message>
    <message>
        <source>%1: is %2, not an object</source>
        <translation>%1: オブジェクトではなく %2 です</translation>
    </message>
    <message>
        <source>%1: is not valid JSON (%2)</source>
        <translation>%1: 有効な JSON ではありません (%2)</translation>
    </message>
    <message>
        <source>%1: not a JSON object</source>
        <translation>%1: JSON オブジェクトではありません</translation>
    </message>
    <message>
        <source>%1: repeats the key %2; %3</source>
        <translation>%1: キー %2 が重複しています。%3</translation>
    </message>
    <message>
        <source>%1: schema_version %2 is not %3; %4</source>
        <translation>%1: schema_version %2 は %3 ではありません。%4</translation>
    </message>
    <message>
        <source>cannot be serialised (%1)</source>
        <translation>保存用の形式に変換できません (%1)</translation>
    </message>
    <message>
        <source>trusting nothing in it</source>
        <translation>このファイルの許可はすべて無効として扱います</translation>
    </message>
    <message>
        <source>%1: no &quot;confirmed&quot; object</source>
        <translation>%1: &quot;confirmed&quot; オブジェクトがありません</translation>
    </message>
    <message>
        <source>%1: not an absolute path; dropped</source>
        <translation>%1: 絶対パスではないため、除外しました</translation>
    </message>
    <message>
        <source>%1: not a launcher fingerprint; dropped</source>
        <translation>%1: 起動ファイルのフィンガープリントではないため、除外しました</translation>
    </message>
    <message>
        <source>%1: &quot;commands&quot; is not an object; dropped</source>
        <translation>%1: &quot;commands&quot; がオブジェクトではないため、除外しました</translation>
    </message>
    <message>
        <source>%1: not an absolute path; commands dropped</source>
        <translation>%1: 絶対パスではないため、コマンドを除外しました</translation>
    </message>
    <message>
        <source>%1: commands are not a list; dropped</source>
        <translation>%1: コマンドがリストではないため、除外しました</translation>
    </message>
    <message>
        <source>%1: not a command fingerprint; dropped</source>
        <translation>%1: コマンドのフィンガープリントではないため、除外しました</translation>
    </message>
    <message>
        <source>not saved, so this lasts until the app closes: %1</source>
        <translation>保存していないため、アプリを閉じるまでの間だけ有効です: %1</translation>
    </message>
    <message>
        <source>port %1 is already bound</source>
        <translation>ポート %1 はすでに使用中です</translation>
    </message>
    <message>
        <source>socket %1 is already in use</source>
        <translation>ソケット %1 はすでに使用中です</translation>
    </message>
    <message>
        <source>%1 is already running under this manager</source>
        <translation>%1 はすでにこのアプリの管理下で実行中です</translation>
    </message>
    <message>
        <source>%1 is still stopping</source>
        <translation>%1 はまだ停止処理中です</translation>
    </message>
    <message numerus="yes">
        <source>%1: %2 process(es) survived the last stop and are still running: %3</source>
        <translation>
            <numerusform>%1: 前回の停止で終わらなかった %2 個のプロセスがまだ動作しています: %3</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 is already being started</source>
        <translation>%1 はすでに起動中です</translation>
    </message>
    <message>
        <source>the app is closing</source>
        <translation>アプリを終了しています</translation>
    </message>
    <message numerus="yes">
        <source>%1 stopped, but %2 process(es) could not be signalled: %3</source>
        <translation>
            <numerusform>%1 は停止しましたが、%2 個のプロセスにシグナルを送れませんでした: %3</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 stopped, but %2 process(es) in its group were still running afterwards: %3</source>
        <translation>
            <numerusform>%1 は停止しましたが、同じグループの %2 個のプロセスがまだ動作していました: %3</numerusform>
        </translation>
    </message>
    <message>
        <source>could not check port %1 after stopping: %2</source>
        <translation>停止後にポート %1 を確認できませんでした: %2</translation>
    </message>
    <message>
        <source>%1 stopped, but port %2 is still bound; nothing was signalled for whatever holds it</source>
        <translation>%1 は停止しましたが、ポート %2 はまだ使用中です。使用しているプロセスには何も行っていません</translation>
    </message>
    <message>
        <source>could not check %1 after stopping: %2</source>
        <translation>停止後に %1 を確認できませんでした: %2</translation>
    </message>
    <message>
        <source>could not check %1 after stopping</source>
        <translation>停止後に %1 を確認できませんでした</translation>
    </message>
    <message>
        <source>%1 stopped, but %2 is still in use</source>
        <translation>%1 は停止しましたが、%2 はまだ使用中です</translation>
    </message>
    <message>
        <source>The file is not saved as UTF-8 text.</source>
        <translation>ファイルが UTF-8 のテキストとして保存されていません。</translation>
    </message>
    <message>
        <source>The file has a typing mistake near line %1, or the line above it, often a missing or extra comma or quote mark.</source>
        <translation>%1 行目付近、またはその上の行に入力ミスがあります。多くの場合、コンマや引用符が足りないか、余分にあることが原因です。</translation>
    </message>
    <message>
        <source>The file has a typing mistake near line %1, often a missing or extra comma or quote mark.</source>
        <translation>%1 行目付近に入力ミスがあります。多くの場合、コンマや引用符が足りないか、余分にあることが原因です。</translation>
    </message>
    <message>
        <source>The file holds something no theme file needs.</source>
        <translation>テーマファイルには不要なものが含まれています。</translation>
    </message>
    <message>
        <source>This is not a theme file.</source>
        <translation>テーマファイルではありません。</translation>
    </message>
    <message>
        <source>The file cannot be read: %1.</source>
        <translation>ファイルを読み取れません: %1。</translation>
    </message>
    <message>
        <source>This theme was made for a newer version of this app.</source>
        <translation>このテーマは、このアプリの新しいバージョン用に作られています。</translation>
    </message>
    <message numerus="yes">
        <source>And %1 more problem(s).</source>
        <translation>
            <numerusform>ほかに %1 件の問題があります。</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>And %1 more ignored.</source>
        <translation>
            <numerusform>ほかに %1 件を無視しました。</numerusform>
        </translation>
    </message>
    <message>
        <source>“%1” is given twice.</source>
        <translation>「%1」が 2 回指定されています。</translation>
    </message>
    <message>
        <source>“schema_version” is missing.</source>
        <translation>「schema_version」がありません。</translation>
    </message>
    <message>
        <source>“schema_version” must be the number %1.</source>
        <translation>「schema_version」は数値の %1 にしてください。</translation>
    </message>
    <message>
        <source>“is_dark” is missing.</source>
        <translation>「is_dark」がありません。</translation>
    </message>
    <message>
        <source>“is_dark” must be true or false, without quote marks.</source>
        <translation>「is_dark」は、引用符を付けずに true か false にしてください。</translation>
    </message>
    <message>
        <source>“%1” is not part of a theme and was ignored.</source>
        <translation>「%1」はテーマの項目ではないため、無視しました。</translation>
    </message>
    <message>
        <source>“colours” is missing.</source>
        <translation>「colours」がありません。</translation>
    </message>
    <message>
        <source>“%1” must be spelled “colours” here.</source>
        <translation>「%1」は、ここでは「colours」と書いてください。</translation>
    </message>
    <message>
        <source>“%1” must hold the colours, between { and }.</source>
        <translation>「%1」には、{ と } の間に色を指定してください。</translation>
    </message>
    <message>
        <source>“name” is missing.</source>
        <translation>「name」がありません。</translation>
    </message>
    <message>
        <source>“name” must be text in quote marks.</source>
        <translation>「name」は引用符で囲んだ文字列にしてください。</translation>
    </message>
    <message numerus="yes">
        <source>“name” is longer than %1 characters.</source>
        <translation>
            <numerusform>「name」が %1 文字を超えています。</numerusform>
        </translation>
    </message>
    <message>
        <source>“name” must hold at least one letter or digit.</source>
        <translation>「name」には文字か数字を 1 つ以上含めてください。</translation>
    </message>
    <message>
        <source>The colour “%1” is missing.</source>
        <translation>色「%1」がありません。</translation>
    </message>
    <message>
        <source>The colour “%1” is %2; write it as # and six digits or letters a to f, in quote marks, such as &quot;#1b2a44&quot;.</source>
        <translation>色「%1」が %2 になっています。&quot;#1b2a44&quot; のように、# の後に 0～9 または a～f を 6 文字続け、引用符で囲んでください。</translation>
    </message>
    <message>
        <source>The colour “%1” is not text; write it as # and six digits or letters a to f, in quote marks, such as &quot;#1b2a44&quot;.</source>
        <translation>色「%1」が文字列ではありません。&quot;#1b2a44&quot; のように、# の後に 0～9 または a～f を 6 文字続け、引用符で囲んでください。</translation>
    </message>
    <message>
        <source>The colour “%1” is missing, so “%2” is used.</source>
        <translation>色「%1」がないため、「%2」を使用します。</translation>
    </message>
    <message>
        <source>The colour “%1” is not used and was ignored.</source>
        <translation>色「%1」は使われないため、無視しました。</translation>
    </message>
    <message>
        <source>The folder of your own themes, %1, could not be read, so they are not in the list: %2</source>
        <translation>自作テーマのフォルダー %1 を読み取れなかったため、一覧に表示されません: %2</translation>
    </message>
    <message numerus="yes">
        <source>It was not read: the app reads only %1 theme files.</source>
        <translation>
            <numerusform>読み取っていません。このアプリが読み取るテーマファイルは %1 個までです。</numerusform>
        </translation>
    </message>
    <message>
        <source>Its name was changed by hand, or it was copied here; use Import a theme.</source>
        <translation>ファイル名が手作業で変更されたか、ファイルがここに直接コピーされています。「テーマをインポート」を使ってください。</translation>
    </message>
    <message numerus="yes">
        <source>The app keeps at most %1 theme files, and there are %2. Remove one first, under Settings &gt; Theme &gt; Remove a theme.</source>
        <translation>
            <numerusform>保存できるテーマファイルは %1 個までですが、現在 %2 個あります。先に「設定 &gt; テーマ &gt; テーマを削除」で 1 つ削除してください。</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>The app keeps at most %1 theme files, and there are %2. Remove %3 first, under Settings &gt; Theme &gt; Remove a theme.</source>
        <translation>
            <numerusform>保存できるテーマファイルは %1 個までですが、現在 %2 個あります。先に「設定 &gt; テーマ &gt; テーマを削除」で %3 個削除してください。</numerusform>
        </translation>
    </message>
    <message>
        <source>%1: is not a file in the folder</source>
        <translation>%1: フォルダー内のファイルではありません</translation>
    </message>
    <message>
        <source>%1: could not be deleted (%2)</source>
        <translation>%1: 削除できませんでした (%2)</translation>
    </message>
    <message>
        <source>The desktop&apos;s bin did not take %1, so nothing was deleted.</source>
        <translation>%1 をデスクトップのゴミ箱に移動できなかったため、何も削除しませんでした。</translation>
    </message>
    <message>
        <source>High contrast (light)</source>
        <translation>ハイコントラスト (ライト)</translation>
    </message>
    <message>
        <source>High contrast (dark)</source>
        <translation>ハイコントラスト (ダーク)</translation>
    </message>
    <message>
        <source>%1 has not been confirmed for this project</source>
        <translation>%1 はこのプロジェクトでまだ許可されていません</translation>
    </message>
    <message>
        <source>package.json has no readable `%1` script, or a script or a settings file around it could not be read</source>
        <translation>package.json に読み取れる `%1` スクリプトがないか、スクリプトまたは関連する設定ファイルを読み取れませんでした</translation>
    </message>
    <message>
        <source>%1 is unreadable, so a change to it could not re-arm the trust gate</source>
        <translation>%1 を読み取れないため、変更されても再確認を求めることができません</translation>
    </message>
    <message>
        <source>%1 is too long to show you before you say yes. Make it shorter, or put the command in a file called start.sh and use ./start.sh</source>
        <translation>%1 は長すぎて、許可していただく前に全体を表示できません。短くするか、コマンドを start.sh というファイルに書いて ./start.sh を使ってください</translation>
    </message>
    <message>
        <source>`%1` can mean two different files, because this program may ignore a link before `..`. Write the path without `..`</source>
        <translation>`%1` は 2 つの異なるファイルを指す可能性があります。このプログラムは `..` の前のリンクを無視することがあるためです。`..` を使わずにパスを書いてください</translation>
    </message>
    <message>
        <source>the app cannot check what `%1` runs. It can check a file of the project (./serve.sh, with any options), one file with no options after a program known to run it (python3 app.py), `npm start`, `npm run` and a script name (or pnpm, yarn, bun), `make` and a target with no options, and some frameworks&apos; own commands. For anything else, put the command in a file called start.sh and use ./start.sh</source>
        <translation>`%1` が何を実行するのか、このアプリでは確認できません。確認できるのは、プロジェクト内のファイル (./serve.sh など。オプションも可)、ファイルを実行することがわかっているプログラムとオプションなしのファイル 1 つ (python3 app.py)、`npm start`、`npm run` とスクリプト名 (pnpm、yarn、bun も可)、`make` とオプションなしのターゲット、一部のフレームワーク独自のコマンドです。それ以外の場合は、コマンドを start.sh というファイルに書き、./start.sh を使ってください</translation>
    </message>
    <message>
        <source>cannot resolve %1: %2</source>
        <translation>%1 の場所を特定できません: %2</translation>
    </message>
    <message>
        <source>%1 resolves to %2, outside the project directory</source>
        <translation>%1 の実際の場所は %2 で、プロジェクトのフォルダーの外にあります</translation>
    </message>
    <message>
        <source>%1 is not a regular file</source>
        <translation>%1 は通常のファイルではありません</translation>
    </message>
    <message numerus="yes">
        <source>%1 is larger than %2 bytes, so it cannot be fingerprinted whole and a change past the cap would not re-arm the trust gate</source>
        <translation>
            <numerusform>%1 は %2 バイトを超えているため、全体を記録できません。上限より後ろが変更されても再確認を求めることができません</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 is group- or other-writable: another account could change what it says after you confirm it. To fix this, run: %2</source>
        <translation>%1 はグループまたはほかのユーザーが書き込めるため、許可した後に別のアカウントが内容を変更できてしまいます。修正するには次を実行してください: %2</translation>
    </message>
    <message>
        <source>%1 is owned by uid %2, who can rewrite it after it is confirmed</source>
        <translation>%1 の所有者 (UID %2) は、許可した後でも内容を書き換えることができます</translation>
    </message>
    <message>
        <source>cannot read %1: %2</source>
        <translation>%1 を読み取れません: %2</translation>
    </message>
    <message>
        <source>%1: too many levels of symbolic links</source>
        <translation>%1: シンボリックリンクの階層が深すぎます</translation>
    </message>
    <message>
        <source>%1 is owned by uid %2, who can replace the launcher after it is confirmed</source>
        <translation>%1 の所有者 (UID %2) は、許可した後でも起動ファイルを置き換えることができます</translation>
    </message>
    <message>
        <source>%1 is group- or other-writable without the sticky bit: another account could replace a file in it after you confirm it. To fix this, run: %2</source>
        <translation>%1 はスティッキービットなしでグループまたはほかのユーザーが書き込めるため、許可した後に別のアカウントが中のファイルを置き換えることができてしまいます。修正するには次を実行してください: %2</translation>
    </message>
    <message>
        <source>(this file is used; what it holds is not shown)</source>
        <translation>(このファイルを使用します。内容は表示していません)</translation>
    </message>
    <message>
        <source>“%1” is the name of a theme that comes with the app. Give yours another name.</source>
        <translation>「%1」はアプリに付属するテーマの名前です。別の名前を付けてください。</translation>
    </message>
</context>
<context>
    <name>FirstRunDialog</name>
    <message>
        <source>%1 — %2, port not found</source>
        <translation>%1 — %2、ポート不明</translation>
    </message>
    <message>
        <source>%1 — %2, port %3</source>
        <translation>%1 — %2、ポート %3</translation>
    </message>
    <message>
        <source>Projects found</source>
        <translation>見つかったプロジェクト</translation>
    </message>
    <message>
        <source>Services could not be checked, so no project is ticked. Tick each project you want in the list. The others are hidden: tick Show hidden projects in the View menu to see them. Nothing is saved until you press Save.</source>
        <translation>サービスを確認できなかったため、どのプロジェクトにもチェックを付けていません。一覧に表示したいプロジェクトにチェックを付けてください。ほかのプロジェクトは非表示になります。表示するには「表示」メニューの「非表示のプロジェクトを表示」にチェックを付けてください。「保存」を押すまで何も保存されません。</translation>
    </message>
    <message>
        <source>Untick any project you do not want in the list. It is then hidden: tick Show hidden projects in the View menu to see it. Nothing is saved until you press Save.</source>
        <translation>一覧に表示しないプロジェクトはチェックを外してください。外したプロジェクトは非表示になります。表示するには「表示」メニューの「非表示のプロジェクトを表示」にチェックを付けてください。「保存」を押すまで何も保存されません。</translation>
    </message>
    <message>
        <source>No projects were found. Save keeps an empty list, so the next start does not scan again; Rescan looks again at any time.</source>
        <translation>プロジェクトが見つかりませんでした。「保存」を押すと空の一覧が保存され、次回の起動時にはスキャンしません。「再スキャン」でいつでも探し直せます。</translation>
    </message>
    <message>
        <source>Not added, or not fully read:</source>
        <translation>追加しなかったもの、または最後まで読み取れなかったもの:</translation>
    </message>
    <message>
        <source>Services could not be checked</source>
        <translation>サービスを確認できませんでした</translation>
    </message>
    <message>
        <source>&amp;Save</source>
        <translation>保存(&amp;S)</translation>
    </message>
    <message>
        <source>&amp;Not now</source>
        <translation>後で(&amp;N)</translation>
    </message>
    <message>
        <source>Ticked: %1 of %2</source>
        <translation>選択中: %2 件中 %1 件</translation>
    </message>
</context>
<context>
    <name>LogPanel</name>
    <message>
        <source>Last error: %1</source>
        <translation>最後のエラー: %1</translation>
    </message>
    <message>
        <source>Copied the last error: %1</source>
        <translation>最後のエラーをコピーしました: %1</translation>
    </message>
    <message>
        <source>No match for %1.</source>
        <translation>%1 は見つかりませんでした。</translation>
    </message>
    <message>
        <source>Found: %1</source>
        <translation>見つかりました: %1</translation>
    </message>
    <message>
        <source>Searched from the bottom again. Found: %1</source>
        <translation>末尾に戻って検索しました。見つかりました: %1</translation>
    </message>
    <message>
        <source>Searched from the top again. Found: %1</source>
        <translation>先頭に戻って検索しました。見つかりました: %1</translation>
    </message>
    <message>
        <source>No error lines in this output.</source>
        <translation>この出力にエラーの行はありません。</translation>
    </message>
    <message>
        <source>The system journal cannot be read here, so this service&apos;s output cannot be shown.</source>
        <translation>ここではシステムジャーナルを読み取れないため、このサービスの出力を表示できません。</translation>
    </message>
    <message>
        <source>Docker cannot be run here, so this project&apos;s output cannot be shown.</source>
        <translation>ここでは Docker を実行できないため、このプロジェクトの出力を表示できません。</translation>
    </message>
    <message>
        <source>%1 is not a valid unit name, so its output cannot be shown.</source>
        <translation>%1 は有効なユニット名ではないため、出力を表示できません。</translation>
    </message>
    <message>
        <source>The journal reader failed: %1</source>
        <translation>ジャーナルの読み取りに失敗しました: %1</translation>
    </message>
    <message>
        <source>The journal reader stopped (exit %1).</source>
        <translation>ジャーナルの読み取りが終了しました (終了コード %1)。</translation>
    </message>
    <message>
        <source>Docker has no more output to give (exit %1). Its containers have stopped, or Docker has.</source>
        <translation>Docker からの出力は終わりました (終了コード %1)。コンテナまたは Docker が停止しています。</translation>
    </message>
    <message>
        <source>Docker&apos;s output cannot be read: %1</source>
        <translation>Docker の出力を読み取れません: %1</translation>
    </message>
    <message>
        <source>The log file cannot be read: %1</source>
        <translation>ログファイルを読み取れません: %1</translation>
    </message>
    <message>
        <source>There is no output to show for this project.</source>
        <translation>このプロジェクトには表示できる出力がありません。</translation>
    </message>
    <message>
        <source>This server was not started by this app, so its output is not available here. Anything below is from earlier runs this app started.</source>
        <translation>このサーバーはこのアプリが起動したものではないため、出力を表示できません。下に出力がある場合は、以前にこのアプリが起動したときのものです。</translation>
    </message>
    <message>
        <source>Following new output.</source>
        <translation>新しい出力を自動で表示しています。</translation>
    </message>
    <message>
        <source>Paused while you read earlier output. Press Ctrl+End to follow new output again.</source>
        <translation>以前の出力を表示しているため、自動スクロールを一時停止しています。Ctrl+End を押すと再開します。</translation>
    </message>
    <message>
        <source>Showing only the lines that look like errors.</source>
        <translation>エラーと思われる行だけを表示しています。</translation>
    </message>
    <message>
        <source>Output of %1</source>
        <translation>%1 の出力</translation>
    </message>
    <message>
        <source>Close</source>
        <translation>閉じる</translation>
    </message>
    <message>
        <source>Close the output of %1</source>
        <translation>%1 の出力を閉じる</translation>
    </message>
    <message>
        <source>Jump to last &amp;error</source>
        <translation>最後のエラーへ移動(&amp;E)</translation>
    </message>
    <message>
        <source>Jump to the last error in the output of %1</source>
        <translation>%1 の出力の最後のエラーへ移動</translation>
    </message>
    <message>
        <source>&amp;Copy last error</source>
        <translation>最後のエラーをコピー(&amp;C)</translation>
    </message>
    <message>
        <source>Copy the last error in the output of %1</source>
        <translation>%1 の出力の最後のエラーをコピー</translation>
    </message>
    <message>
        <source>F&amp;ind:</source>
        <translation>検索(&amp;I):</translation>
    </message>
    <message>
        <source>Find in the output of %1</source>
        <translation>%1 の出力を検索</translation>
    </message>
    <message>
        <source>Find &amp;next</source>
        <translation>次を検索(&amp;N)</translation>
    </message>
    <message>
        <source>F3, or Enter in the find box</source>
        <translation>F3、または検索欄で Enter</translation>
    </message>
    <message>
        <source>Find &amp;previous</source>
        <translation>前を検索(&amp;P)</translation>
    </message>
    <message>
        <source>Shift+F3</source>
        <translation>Shift+F3</translation>
    </message>
    <message>
        <source>Errors &amp;only</source>
        <translation>エラーのみ(&amp;O)</translation>
    </message>
    <message>
        <source>Hide every line that does not look like an error.</source>
        <translation>エラーと思われる行以外を隠します。</translation>
    </message>
    <message>
        <source>No error lines yet.</source>
        <translation>エラーの行はまだありません。</translation>
    </message>
    <message>
        <source>No output yet.</source>
        <translation>出力はまだありません。</translation>
    </message>
</context>
<context>
    <name>PortLookupDialog</name>
    <message>
        <source>What&apos;s using a port?</source>
        <translation>ポートの使用状況</translation>
    </message>
    <message>
        <source>&amp;Port:</source>
        <translation>ポート(&amp;P):</translation>
    </message>
    <message>
        <source>Copy &amp;answer</source>
        <translation>結果をコピー(&amp;A)</translation>
    </message>
    <message>
        <source>Type a port number from %1 to %2.</source>
        <translation>%1～%2 のポート番号を入力してください。</translation>
    </message>
</context>
<context>
    <name>ProjectRow</name>
    <message>
        <source>Suggested: %1, free and used by no other project.</source>
        <translation>おすすめ: %1 (空いていて、ほかのプロジェクトも使っていません)。</translation>
    </message>
    <message>
        <source>Now port %1. Suggested: %2, free and used by no other project.</source>
        <translation>現在のポートは %1 です。おすすめ: %2 (空いていて、ほかのプロジェクトも使っていません)。</translation>
    </message>
    <message>
        <source>Not started when you logged in: %1. Each one&apos;s row says why.</source>
        <translation>ログイン時に起動しなかったプロジェクト: %1。理由はそれぞれの行に表示しています。</translation>
    </message>
    <message>
        <source>Stopped on its own: %1. Its log says why.</source>
        <translation>予期せず停止したプロジェクト: %1。原因はログで確認できます。</translation>
    </message>
    <message numerus="yes">
        <source>%1 new</source>
        <translation>
            <numerusform>新規 %1 件</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 changed</source>
        <translation>
            <numerusform>変更 %1 件</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 port no longer detected</source>
        <translation>
            <numerusform>ポートを検出できなくなったもの %1 件</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 override differs</source>
        <translation>
            <numerusform>手動設定と検出結果の相違 %1 件</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 duplicate</source>
        <translation>
            <numerusform>重複 %1 件</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>%1 missing</source>
        <translation>
            <numerusform>見つからないもの %1 件</numerusform>
        </translation>
    </message>
    <message>
        <source>, </source>
        <comment>list separator</comment>
        <translation>、</translation>
    </message>
    <message>
        <source>Rescan: no changes</source>
        <translation>再スキャン: 変更なし</translation>
    </message>
    <message>
        <source>Rescan: %1</source>
        <translation>再スキャン: %1</translation>
    </message>
    <message>
        <source>Import: no changes</source>
        <translation>インポート: 変更なし</translation>
    </message>
    <message>
        <source>Import: %1</source>
        <translation>インポート: %1</translation>
    </message>
    <message>
        <source>The processes keep changing while you decide. %1&apos;s socket is held by these right now. Stop the ones listed? A process that starts after this is not stopped.</source>
        <translation>確認している間にもプロセスが変わり続けています。現在 %1 のソケットを使用しているのは次のプロセスです。これらを停止しますか? この後に開始したプロセスは停止しません。</translation>
    </message>
    <message>
        <source>The processes keep changing while you decide. %1&apos;s port is held by these right now. Stop the ones listed? A process that starts after this is not stopped.</source>
        <translation>確認している間にもプロセスが変わり続けています。現在 %1 のポートを使用しているのは次のプロセスです。これらを停止しますか? この後に開始したプロセスは停止しません。</translation>
    </message>
    <message>
        <source>The processes changed while you were deciding. %1&apos;s socket is now held by these. Stop all of them?</source>
        <translation>確認している間にプロセスが変わりました。現在 %1 のソケットを使用しているのは次のプロセスです。すべて停止しますか?</translation>
    </message>
    <message>
        <source>The processes changed while you were deciding. %1&apos;s port is now held by these. Stop all of them?</source>
        <translation>確認している間にプロセスが変わりました。現在 %1 のポートを使用しているのは次のプロセスです。すべて停止しますか?</translation>
    </message>
    <message>
        <source>%1&apos;s socket is held by a server this manager did not start. Stopping it stops all of these processes:</source>
        <translation>%1 のソケットは、このアプリが起動していないサーバーが使用しています。停止すると、次のプロセスがすべて停止します:</translation>
    </message>
    <message>
        <source>%1&apos;s port is held by a server this manager did not start. Stopping it stops all of these processes:</source>
        <translation>%1 のポートは、このアプリが起動していないサーバーが使用しています。停止すると、次のプロセスがすべて停止します:</translation>
    </message>
    <message>
        <source>The search for browsers was cut short, so some may be missing from the browser lists</source>
        <translation>ブラウザーを探す処理が途中で打ち切られたため、ブラウザーの一覧に表示されないものがある可能性があります</translation>
    </message>
    <message>
        <source>The text size cannot be changed on this desktop</source>
        <translation>このデスクトップでは文字サイズを変更できません</translation>
    </message>
    <message>
        <source>The text size could not be saved: %1</source>
        <translation>文字サイズを保存できませんでした: %1</translation>
    </message>
    <message>
        <source>The text size was saved, but may not survive a crash: %1</source>
        <translation>文字サイズを保存しましたが、クラッシュすると失われる可能性があります: %1</translation>
    </message>
    <message>
        <source>an internal error, recorded in the log</source>
        <translation>内部エラー (ログに記録しました)</translation>
    </message>
    <message>
        <source>&amp;File</source>
        <translation>ファイル(&amp;F)</translation>
    </message>
    <message>
        <source>&amp;Rescan projects</source>
        <translation>プロジェクトを再スキャン(&amp;R)</translation>
    </message>
    <message>
        <source>&amp;Export profile...</source>
        <translation>プロファイルをエクスポート(&amp;E)...</translation>
    </message>
    <message>
        <source>&amp;Import profile...</source>
        <translation>プロファイルをインポート(&amp;I)...</translation>
    </message>
    <message>
        <source>&amp;Quit</source>
        <translation>終了(&amp;Q)</translation>
    </message>
    <message>
        <source>&amp;View</source>
        <translation>表示(&amp;V)</translation>
    </message>
    <message>
        <source>&amp;Centre on screen</source>
        <translation>画面の中央に移動(&amp;C)</translation>
    </message>
    <message>
        <source>&amp;Centre on screen (unavailable on this desktop)</source>
        <translation>画面の中央に移動(&amp;C) (このデスクトップでは使えません)</translation>
    </message>
    <message>
        <source>This desktop does not let an application place its own window, and KDE&apos;s window manager could not be reached.</source>
        <translation>このデスクトップではアプリが自分のウィンドウの位置を決められず、KDE のウィンドウマネージャーにも接続できませんでした。</translation>
    </message>
    <message>
        <source>Show &amp;hidden projects</source>
        <translation>非表示のプロジェクトを表示(&amp;H)</translation>
    </message>
    <message>
        <source>What&apos;s using a &amp;port...</source>
        <translation>ポートの使用状況(&amp;P)...</translation>
    </message>
    <message>
        <source>&amp;Settings</source>
        <translation>設定(&amp;S)</translation>
    </message>
    <message>
        <source>&amp;Theme</source>
        <translation>テーマ(&amp;T)</translation>
    </message>
    <message>
        <source>&amp;Follow system</source>
        <translation>システムに合わせる(&amp;F)</translation>
    </message>
    <message>
        <source>&amp;Import a theme...</source>
        <translation>テーマをインポート(&amp;I)...</translation>
    </message>
    <message>
        <source>&amp;Save this theme as a file...</source>
        <translation>このテーマをファイルに保存(&amp;S)...</translation>
    </message>
    <message>
        <source>&amp;Remove a theme</source>
        <translation>テーマを削除(&amp;R)</translation>
    </message>
    <message>
        <source>&amp;How to make a theme</source>
        <translation>テーマの作り方(&amp;H)</translation>
    </message>
    <message>
        <source>&amp;Back to %1</source>
        <translation>%1 に戻す(&amp;B)</translation>
    </message>
    <message>
        <source>Te&amp;xt size</source>
        <translation>文字サイズ(&amp;X)</translation>
    </message>
    <message>
        <source>%1 %</source>
        <translation>%1 %</translation>
    </message>
    <message>
        <source>&amp;Preferences...</source>
        <translation>環境設定(&amp;P)...</translation>
    </message>
    <message>
        <source>Check for &amp;updates</source>
        <translation>更新を確認(&amp;U)</translation>
    </message>
    <message>
        <source>The theme could not be saved: %1</source>
        <translation>テーマを保存できませんでした: %1</translation>
    </message>
    <message>
        <source>The theme was saved, but may not survive a crash: %1</source>
        <translation>テーマを保存しましたが、クラッシュすると失われる可能性があります: %1</translation>
    </message>
    <message>
        <source>The theme action failed: %1</source>
        <translation>テーマの操作に失敗しました: %1</translation>
    </message>
    <message>
        <source>The theme “%1” is now in use. Ctrl+Shift+T goes back to %2.</source>
        <translation>テーマ「%1」に切り替えました。Ctrl+Shift+T で %2 に戻せます。</translation>
    </message>
    <message>
        <source>Its file was saved, but may not survive a crash: %1</source>
        <translation>ファイルを保存しましたが、クラッシュすると失われる可能性があります: %1</translation>
    </message>
    <message>
        <source>“%1” was removed.</source>
        <translation>「%1」を削除しました。</translation>
    </message>
    <message>
        <source>Theme saved to %1, but may not survive a crash: %2</source>
        <translation>テーマを %1 に保存しましたが、クラッシュすると失われる可能性があります: %2</translation>
    </message>
    <message>
        <source>Theme saved to %1</source>
        <translation>テーマを %1 に保存しました</translation>
    </message>
    <message>
        <source>Import a theme</source>
        <translation>テーマをインポート</translation>
    </message>
    <message>
        <source>Themes (*.json)</source>
        <translation>テーマ (*.json)</translation>
    </message>
    <message>
        <source>Save this theme as a file</source>
        <translation>このテーマをファイルに保存</translation>
    </message>
    <message>
        <source>Settings are not available yet.</source>
        <translation>設定はまだ使用できません。</translation>
    </message>
    <message>
        <source>Export profile</source>
        <translation>プロファイルをエクスポート</translation>
    </message>
    <message>
        <source>Profiles (*.json)</source>
        <translation>プロファイル (*.json)</translation>
    </message>
    <message>
        <source>Replace file?</source>
        <translation>ファイルを置き換えますか?</translation>
    </message>
    <message>
        <source>%1 already exists.

Replace it?</source>
        <translation>%1 はすでに存在します。

置き換えますか?</translation>
    </message>
    <message>
        <source>Import profile</source>
        <translation>プロファイルをインポート</translation>
    </message>
    <message>
        <source>Profile saved to %1, but may not survive a crash: %2</source>
        <translation>プロファイルを %1 に保存しましたが、クラッシュすると失われる可能性があります: %2</translation>
    </message>
    <message>
        <source>Profile not saved: %1</source>
        <translation>プロファイルを保存していません: %1</translation>
    </message>
    <message>
        <source>Profile saved to %1</source>
        <translation>プロファイルを %1 に保存しました</translation>
    </message>
    <message>
        <source>This profile also holds preferences: theme, text size, language, refresh interval, log size, error words, shortcuts and update checks. Use them instead of yours?</source>
        <translation>このプロファイルには環境設定 (テーマ、文字サイズ、言語、更新間隔、ログのサイズ、エラーとみなす語、ショートカット、更新の確認) も含まれています。現在の設定の代わりに使いますか?</translation>
    </message>
    <message>
        <source>This server was not started here. Continue?</source>
        <translation>このサーバーはこのアプリが起動したものではありません。続けますか?</translation>
    </message>
    <message>
        <source>This is the project&apos;s own service</source>
        <translation>このプロジェクト自身のサービスです</translation>
    </message>
    <message>
        <source>This is the project&apos;s own service. Continue?</source>
        <translation>このプロジェクト自身のサービスです。続けますか?</translation>
    </message>
    <message>
        <source>%1 is running as its systemd service.

Service:
%2

Program:
%3

Running as uid:
%4

Command:
%5

Started:
%6</source>
        <translation>%1 は自身の systemd サービスとして実行中です。

サービス:
%2

プログラム:
%3

実行ユーザーの UID:
%4

コマンド:
%5

開始日時:
%6</translation>
    </message>
    <message numerus="yes">
        <source>Listed %1 of %2 projects</source>
        <translation>
            <numerusform>%2 件中 %1 件のプロジェクトを一覧に表示しました</numerusform>
        </translation>
    </message>
    <message>
        <source>The profile&apos;s preferences and scan folders were not applied.</source>
        <translation>プロファイルの環境設定とスキャンするフォルダーは適用しませんでした。</translation>
    </message>
    <message>
        <source>Profile not loaded: %1</source>
        <translation>プロファイルを読み込んでいません: %1</translation>
    </message>
    <message>
        <source>The profile&apos;s preferences and folders could not be applied: an internal error, recorded in the log</source>
        <translation>プロファイルの環境設定とフォルダーを適用できませんでした: 内部エラー (ログに記録しました)</translation>
    </message>
    <message>
        <source>Use the profile&apos;s preferences?</source>
        <translation>プロファイルの環境設定を使いますか?</translation>
    </message>
    <message>
        <source>Filter…</source>
        <translation>絞り込み…</translation>
    </message>
    <message>
        <source>Filter projects by name</source>
        <translation>プロジェクトを名前で絞り込む</translation>
    </message>
    <message>
        <source>Stop &amp;all</source>
        <translation>すべて停止(&amp;A)</translation>
    </message>
    <message>
        <source>Stop all running servers</source>
        <translation>実行中のサーバーをすべて停止</translation>
    </message>
    <message>
        <source>No notifications.</source>
        <translation>通知はありません。</translation>
    </message>
    <message>
        <source>Notifications</source>
        <translation>通知</translation>
    </message>
    <message>
        <source>Dismiss</source>
        <translation>閉じる</translation>
    </message>
    <message>
        <source>Dismiss message</source>
        <translation>メッセージを閉じる</translation>
    </message>
    <message>
        <source>What&apos;s &amp;new</source>
        <translation>新機能(&amp;N)</translation>
    </message>
    <message>
        <source>What&apos;s new in the update</source>
        <translation>この更新の新機能</translation>
    </message>
    <message>
        <source>Local Web Server Manager %1</source>
        <translation>Local Web Server Manager %1</translation>
    </message>
    <message numerus="yes">
        <source>%1 (+%2 more)</source>
        <translation>
            <numerusform>%1 (ほか %2 件)</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 started</source>
        <translation>%1 を起動しました</translation>
    </message>
    <message>
        <source>%1 stopped</source>
        <translation>%1 を停止しました</translation>
    </message>
    <message>
        <source>%1 restarted</source>
        <translation>%1 を再起動しました</translation>
    </message>
    <message>
        <source>%1: action finished</source>
        <translation>%1: アクションが完了しました</translation>
    </message>
    <message>
        <source>No update is ready to install.</source>
        <translation>インストールできる更新はありません。</translation>
    </message>
    <message>
        <source>Couldn&apos;t read GitHub&apos;s reply.</source>
        <translation>GitHub の応答を読み取れませんでした。</translation>
    </message>
    <message>
        <source>Couldn&apos;t reach GitHub to check for updates.</source>
        <translation>GitHub に接続できず、更新を確認できませんでした。</translation>
    </message>
    <message>
        <source>Version %1 is available.</source>
        <translation>バージョン %1 を利用できます。</translation>
    </message>
    <message>
        <source>The skipped version could not be saved: %1</source>
        <translation>スキップするバージョンを保存できませんでした: %1</translation>
    </message>
    <message>
        <source>The skipped version was saved, but may not survive a crash: %1</source>
        <translation>スキップするバージョンを保存しましたが、クラッシュすると失われる可能性があります: %1</translation>
    </message>
    <message>
        <source>The Update window&apos;s size could not be saved: %1</source>
        <translation>更新ウィンドウのサイズを保存できませんでした: %1</translation>
    </message>
    <message>
        <source>The Update window&apos;s size was saved, but may not survive a crash: %1</source>
        <translation>更新ウィンドウのサイズを保存しましたが、クラッシュすると失われる可能性があります: %1</translation>
    </message>
    <message>
        <source>The update is installed. The app is about to reopen.</source>
        <translation>更新をインストールしました。まもなくアプリを開き直します。</translation>
    </message>
    <message>
        <source>The update is installed. The app uses it the next time it starts.</source>
        <translation>更新をインストールしました。次回アプリを起動したときから使用されます。</translation>
    </message>
    <message>
        <source>Update installed</source>
        <translation>更新をインストールしました</translation>
    </message>
    <message>
        <source>The update is installed, but the app may not reopen by itself. It will close now. Open Local Web Server Manager again to use the new version.</source>
        <translation>更新をインストールしましたが、アプリが自動では開かない可能性があります。これからアプリを終了します。新しいバージョンを使うには、Local Web Server Manager をもう一度開いてください。</translation>
    </message>
    <message>
        <source>This will execute:
%1

with arguments:
%2</source>
        <translation>次を実行します:
%1

引数:
%2</translation>
    </message>
    <message>
        <source>

which runs, from the project&apos;s own files:
%3</source>
        <translation>

そこから、プロジェクト内の次のファイルが実行されます:
%3</translation>
    </message>
    <message>
        <source>

It will use the port you chose, %4.</source>
        <translation>

設定したポート %4 を使用します。</translation>
    </message>
    <message>
        <source>

Docker also reads these files of the project:
%5</source>
        <translation>

Docker はプロジェクト内の次のファイルも読み取ります:
%5</translation>
    </message>
    <message>
        <source>

Project:
%6

in the folder:
%7</source>
        <translation>

プロジェクト:
%6

フォルダー:
%7</translation>
    </message>
    <message>
        <source>

Docker will do what these files say. That can include downloading programs, building the project&apos;s Dockerfile, and giving containers access to your files. The app asks again if one of the files listed here changes. It does not check the Dockerfile, the downloaded images, or other files these ones point to.</source>
        <translation>

Docker はこれらのファイルの内容どおりに動作します。プログラムのダウンロード、プロジェクトの Dockerfile のビルド、コンテナからあなたのファイルへのアクセスが行われることがあります。ここに表示しているファイルが変更されると、もう一度確認します。Dockerfile、ダウンロードしたイメージ、これらのファイルが参照するほかのファイルは確認しません。</translation>
    </message>
    <message>
        <source>

The app asks again if what is shown here changes, or what the files named here say. It cannot know every file that a program reads.</source>
        <translation>

ここに表示している内容、またはここに挙げたファイルの内容が変わると、もう一度確認します。プログラムが読み取るすべてのファイルを把握することはできません。</translation>
    </message>
    <message>
        <source>What this project runs has changed since you last said yes.</source>
        <translation>前回許可した後に、このプロジェクトが実行する内容が変わりました。</translation>
    </message>
    <message>
        <source>This project needs your yes before the app runs it.</source>
        <translation>このプロジェクトを実行するには、あなたの許可が必要です。</translation>
    </message>
    <message>
        <source>Run this launcher?</source>
        <translation>この起動ファイルを実行しますか?</translation>
    </message>
    <message>
        <source>&amp;Yes</source>
        <translation>はい(&amp;Y)</translation>
    </message>
    <message>
        <source>&amp;No</source>
        <translation>いいえ(&amp;N)</translation>
    </message>
    <message>
        <source>Stop all?</source>
        <translation>すべて停止しますか?</translation>
    </message>
    <message>
        <source>This stops:
%1</source>
        <translation>次を停止します:
%1</translation>
    </message>
    <message>
        <source>

These keep running, because this app does not run them itself; use each one&apos;s own Stop:
%1</source>
        <translation>

次は、このアプリが直接実行しているものではないため、動作し続けます。停止するには、それぞれの「停止」を使ってください:
%1</translation>
    </message>
    <message>
        <source>Start last session&apos;s servers?</source>
        <translation>前回のサーバーを起動しますか?</translation>
    </message>
    <message>
        <source>These were running when the app last closed:
%1

The app cannot tell whether a project with no port number is still running.

Start them again?</source>
        <translation>次のサーバーは、前回アプリを終了したときに実行中でした:
%1

ポート番号のないプロジェクトがまだ実行中かどうかは、アプリでは確認できません。

もう一度起動しますか?</translation>
    </message>
    <message>
        <source>These were running when the app last closed, and are stopped now:
%1

Start them again?</source>
        <translation>次のサーバーは、前回アプリを終了したときに実行中でしたが、現在は停止しています:
%1

もう一度起動しますか?</translation>
    </message>
    <message>
        <source>Start this app when you log in?</source>
        <translation>ログイン時にこのアプリを起動しますか?</translation>
    </message>
    <message>
        <source>%1 can start when you log in only if this app starts too, and that is turned off.

Start this app each time you log in, waiting in the tray?</source>
        <translation>%1 をログイン時に起動するには、このアプリも起動する必要がありますが、その設定はオフになっています。

ログインするたびにこのアプリを起動し、トレイで待機させますか?</translation>
    </message>
    <message>
        <source>%1 was not started: there is no launcher to show you</source>
        <translation>%1 を起動しませんでした: 確認する起動ファイルがありません</translation>
    </message>
    <message>
        <source>%1 was not restarted</source>
        <translation>%1 を再起動しませんでした</translation>
    </message>
    <message>
        <source>%1 was not started</source>
        <translation>%1 を起動しませんでした</translation>
    </message>
    <message>
        <source>(not a service)</source>
        <translation>(サービスではありません)</translation>
    </message>
    <message>
        <source>%1&apos;s socket is held by a server this manager did not start.

Service:
%2

Program:
%3

Running as uid:
%4

Command:
%5

Started:
%6</source>
        <translation>%1 のソケットは、このアプリが起動していないサーバーが使用しています。

サービス:
%2

プログラム:
%3

実行ユーザーの UID:
%4

コマンド:
%5

開始日時:
%6</translation>
    </message>
    <message>
        <source>%1&apos;s port is held by a server this manager did not start.

Service:
%2

Program:
%3

Running as uid:
%4

Command:
%5

Started:
%6</source>
        <translation>%1 のポートは、このアプリが起動していないサーバーが使用しています。

サービス:
%2

プログラム:
%3

実行ユーザーの UID:
%4

コマンド:
%5

開始日時:
%6</translation>
    </message>
    <message>
        <source>This server was not started here</source>
        <translation>このアプリが起動したサーバーではありません</translation>
    </message>
    <message>
        <source>Stop a server started elsewhere</source>
        <translation>ほかで起動されたサーバーを停止</translation>
    </message>
    <message>
        <source>PID</source>
        <translation>PID</translation>
    </message>
    <message>
        <source>Started</source>
        <translation>開始日時</translation>
    </message>
    <message>
        <source>Program</source>
        <translation>プログラム</translation>
    </message>
    <message>
        <source>Command</source>
        <translation>コマンド</translation>
    </message>
    <message>
        <source>Processes that will be stopped</source>
        <translation>停止するプロセス</translation>
    </message>
    <message>
        <source>Stop them</source>
        <translation>停止する</translation>
    </message>
    <message>
        <source>The server for %1 changed while you were deciding — nothing was stopped; look at its details again</source>
        <translation>確認している間に、%1 のサーバーが変わりました。何も停止していません。もう一度詳細を確認してください</translation>
    </message>
    <message>
        <source>cannot stop %1: %2</source>
        <translation>%1 を停止できません: %2</translation>
    </message>
    <message>
        <source>The server for %1 changed while you were deciding — nothing was restarted; look at its details again</source>
        <translation>確認している間に、%1 のサーバーが変わりました。何も再起動していません。もう一度詳細を確認してください</translation>
    </message>
    <message>
        <source>%1 is running but not listening on one port this app can open; nothing was opened</source>
        <translation>%1 は実行中ですが、このアプリで開けるポートを 1 つに特定できません。何も開いていません</translation>
    </message>
    <message>
        <source>%1 has no port to open</source>
        <translation>%1 には開くポートがありません</translation>
    </message>
    <message>
        <source>%1 changed before its page could open — nothing was opened; try again</source>
        <translation>ページを開く前に %1 の状態が変わりました。何も開いていません。もう一度お試しください</translation>
    </message>
    <message>
        <source>%1 changed while you were deciding — nothing was opened; try again</source>
        <translation>確認している間に %1 の状態が変わりました。何も開いていません。もう一度お試しください</translation>
    </message>
    <message>
        <source>%1&apos;s browser is installed but its desktop entry could not be read - opening in the default</source>
        <translation>%1 用のブラウザーはインストールされていますが、デスクトップエントリーを読み取れませんでした。デフォルトのブラウザーで開きます</translation>
    </message>
    <message>
        <source>%1&apos;s browser was not found, but the browser list was cut short - opening in the default</source>
        <translation>%1 用のブラウザーが見つかりませんでした (ブラウザーの一覧は途中までしか読み取れていません)。デフォルトのブラウザーで開きます</translation>
    </message>
    <message>
        <source>%1&apos;s chosen browser is not installed - opening in the default</source>
        <translation>%1 用に選んだブラウザーがインストールされていません。デフォルトのブラウザーで開きます</translation>
    </message>
    <message>
        <source>Could not open a browser for %1</source>
        <translation>%1 を開くブラウザーを起動できませんでした</translation>
    </message>
    <message>
        <source>%1 is hidden</source>
        <translation>%1 を非表示にしました</translation>
    </message>
    <message>
        <source>%1 is shown again</source>
        <translation>%1 を再び表示しました</translation>
    </message>
    <message>
        <source>%1: the site is now checked every 10 seconds</source>
        <translation>%1: サイトの応答を 10 秒ごとに確認します</translation>
    </message>
    <message>
        <source>%1: the site is not checked</source>
        <translation>%1: サイトの応答を確認しません</translation>
    </message>
    <message>
        <source>%1 will not start when you log in</source>
        <translation>%1 はログイン時に起動しません</translation>
    </message>
    <message>
        <source>%1 will start when you log in, if this app does</source>
        <translation>このアプリがログイン時に起動すれば、%1 も起動します</translation>
    </message>
    <message>
        <source>%1 will start when you log in</source>
        <translation>%1 はログイン時に起動します</translation>
    </message>
    <message>
        <source>%1 cannot start when you log in: your answer could not be saved (%2)</source>
        <translation>%1 はログイン時に起動できません: 許可を保存できませんでした (%2)</translation>
    </message>
    <message>
        <source>A page starts with / and has no spaces</source>
        <translation>ページは / で始まり、空白を含まないものにしてください</translation>
    </message>
    <message>
        <source>%1 checks %2</source>
        <translation>%1 では %2 を確認します</translation>
    </message>
    <message>
        <source>A port is a whole number from %1 to %2</source>
        <translation>ポートは %1～%2 の整数で指定してください</translation>
    </message>
    <message>
        <source>%1 uses its detected port from its next start</source>
        <translation>%1 は、次回の起動から検出されたポートを使います</translation>
    </message>
    <message>
        <source>%1 uses port %2 from its next start</source>
        <translation>%1 は、次回の起動からポート %2 を使います</translation>
    </message>
    <message>
        <source>Port for %1, from %2 to %3. Leave it empty to use the port the project&apos;s own files give:</source>
        <translation>%1 のポート (%2～%3)。プロジェクトのファイルで指定されたポートを使うには、空のままにしてください:</translation>
    </message>
    <message>
        <source>Change port</source>
        <translation>ポートを変更</translation>
    </message>
    <message>
        <source>A socket path starts with / and is at most %1 bytes</source>
        <translation>ソケットのパスは / で始め、%1 バイト以内にしてください</translation>
    </message>
    <message>
        <source>%1 is tracked by its port again</source>
        <translation>%1 の状態を、再びポートで確認します</translation>
    </message>
    <message>
        <source>%1 is tracked by its socket %2 from the next poll</source>
        <translation>%1 の状態を、次回の確認からソケット %2 で調べます</translation>
    </message>
    <message>
        <source>Unix socket</source>
        <translation>Unix ソケット</translation>
    </message>
    <message>
        <source>Full path of the unix socket %1 listens on, such as
/run/user/1000/site.sock. Leave it empty to use the port:</source>
        <translation>%1 が待ち受ける Unix ソケットのフルパス (例:
/run/user/1000/site.sock)。ポートを使うには、空のままにしてください:</translation>
    </message>
    <message>
        <source>%1 uses its detected command from its next start</source>
        <translation>%1 は、次回の起動から検出されたコマンドを使います</translation>
    </message>
    <message>
        <source>%1 uses your command from its next start</source>
        <translation>%1 は、次回の起動から指定したコマンドを使います</translation>
    </message>
    <message>
        <source>%1 will not run its new command when you log in until you press Start and say yes to it</source>
        <translation>%1 の新しいコマンドは、「起動」を押して許可するまで、ログイン時に実行されません</translation>
    </message>
    <message>
        <source>Nothing on this desktop could open %1</source>
        <translation>このデスクトップには %1 を開けるものがありませんでした</translation>
    </message>
    <message>
        <source>%1: nothing was opened — %2</source>
        <translation>%1: 何も開いていません。%2</translation>
    </message>
    <message>
        <source>%1: that menu entry has changed; open the menu again</source>
        <translation>%1: このメニュー項目は変更されています。メニューを開き直してください</translation>
    </message>
    <message>
        <source>%1 was not run</source>
        <translation>%1 を実行しませんでした</translation>
    </message>
    <message>
        <source>%1 will ask again after the app restarts: your answer could not be saved (%2)</source>
        <translation>%1 は、アプリを起動し直すともう一度確認します: 許可を保存できませんでした (%2)</translation>
    </message>
    <message>
        <source>This will run:
%1

Project:
%2

in the folder:
%3

The app asks when a command is new or has changed, and when one of the project&apos;s files that the app knows it runs has changed. It cannot know every file that a program reads.</source>
        <translation>次を実行します:
%1

プロジェクト:
%2

フォルダー:
%3

コマンドが新しいか変更されたとき、またはこのコマンドが実行するとわかっているプロジェクト内のファイルが変更されたときに確認します。プログラムが読み取るすべてのファイルを把握することはできません。</translation>
    </message>
    <message>
        <source>Run this command?</source>
        <translation>このコマンドを実行しますか?</translation>
    </message>
    <message>
        <source>This command needs your yes before the app runs it.</source>
        <translation>このコマンドを実行するには、あなたの許可が必要です。</translation>
    </message>
    <message>
        <source>&amp;Run</source>
        <translation>実行(&amp;R)</translation>
    </message>
    <message>
        <source>&amp;Cancel</source>
        <translation>キャンセル(&amp;C)</translation>
    </message>
    <message numerus="yes">
        <source>%1 was stopped after %2 seconds</source>
        <translation>
            <numerusform>%1 を %2 秒後に中止しました</numerusform>
        </translation>
    </message>
    <message>
        <source>%1 finished</source>
        <translation>%1 が完了しました</translation>
    </message>
    <message>
        <source>%1 failed (exit %2)</source>
        <translation>%1 が失敗しました (終了コード %2)</translation>
    </message>
    <message>
        <source>Custom actions for %1 saved</source>
        <translation>%1 のカスタムアクションを保存しました</translation>
    </message>
    <message>
        <source>Health check</source>
        <translation>応答の確認</translation>
    </message>
    <message>
        <source>Page to ask %1 for, such as /health:</source>
        <translation>%1 の応答を確認するページ (/health など):</translation>
    </message>
    <message>
        <source>%1 may still start without asking: its folder does not answer, so the app cannot tell. Try again when it does.</source>
        <translation>%1 は、確認なしで起動する可能性があります。フォルダーが応答しないため、アプリでは判断できません。応答するようになってから、もう一度お試しください。</translation>
    </message>
    <message>
        <source>%1 will ask before it starts again only until the app closes: the change could not be saved (%2)</source>
        <translation>%1 の起動前に確認するのは、アプリを閉じるまでの間だけです: 変更を保存できませんでした (%2)</translation>
    </message>
    <message>
        <source>%1 will ask before it starts again</source>
        <translation>%1 は、次に起動する前に確認します</translation>
    </message>
    <message>
        <source>%1 opens in %2</source>
        <translation>%1 は %2 で開きます</translation>
    </message>
    <message>
        <source>%1 opens in the default browser</source>
        <translation>%1 はデフォルトのブラウザーで開きます</translation>
    </message>
    <message>
        <source>Rescan</source>
        <translation>再スキャン</translation>
    </message>
    <message>
        <source>Rescan gave up: a folder it reads stopped answering, perhaps a network drive. Try again once it is back.</source>
        <translation>再スキャンを中止しました。読み取り中のフォルダーが応答しなくなりました (ネットワークドライブの可能性があります)。応答するようになってから、もう一度お試しください。</translation>
    </message>
    <message>
        <source>Profile not loaded: a project folder stopped answering, perhaps a network drive. Try again once it is back.</source>
        <translation>プロファイルを読み込んでいません。プロジェクトのフォルダーが応答しなくなりました (ネットワークドライブの可能性があります)。応答するようになってから、もう一度お試しください。</translation>
    </message>
    <message>
        <source>Rescan failed: %1</source>
        <translation>再スキャンに失敗しました: %1</translation>
    </message>
    <message>
        <source>Nothing saved. Press Rescan, or restart, to choose again.</source>
        <translation>何も保存していません。選び直すには、「再スキャン」を押すか、アプリを起動し直してください。</translation>
    </message>
    <message>
        <source>%1 — saved, but may not survive a crash: %2</source>
        <translation>%1 — 保存しましたが、クラッシュすると失われる可能性があります: %2</translation>
    </message>
    <message>
        <source>%1 — not saved: %2</source>
        <translation>%1 — 保存していません: %2</translation>
    </message>
    <message>
        <source>The project list was changed outside the app since it was read; that version is kept as %1</source>
        <translation>プロジェクト一覧を読み取った後に、アプリの外で変更されました。変更されたファイルは %1 として残してあります</translation>
    </message>
    <message>
        <source>A maximised window fills the screen. Restore it to centre it.</source>
        <translation>ウィンドウが最大化されています。中央に移動するには、元のサイズに戻してください。</translation>
    </message>
    <message>
        <source>This desktop would not let the window be moved.</source>
        <translation>このデスクトップではウィンドウを移動できませんでした。</translation>
    </message>
    <message>
        <source>Whether the tray notice was shown could not be saved: %1</source>
        <translation>トレイの案内を表示したことを保存できませんでした: %1</translation>
    </message>
    <message>
        <source>Whether the tray notice was shown was saved, but may not survive a crash: %1</source>
        <translation>トレイの案内を表示したことを保存しましたが、クラッシュすると失われる可能性があります: %1</translation>
    </message>
    <message>
        <source>Auto</source>
        <translation>自動</translation>
    </message>
    <message>
        <source>running</source>
        <translation>実行中</translation>
    </message>
    <message>
        <source>stopped</source>
        <translation>停止中</translation>
    </message>
    <message>
        <source>unknown</source>
        <translation>不明</translation>
    </message>
    <message>
        <source>starting</source>
        <translation>起動中</translation>
    </message>
    <message>
        <source>stopping</source>
        <translation>停止処理中</translation>
    </message>
    <message>
        <source>running (wrong port)</source>
        <translation>実行中 (別のポート)</translation>
    </message>
    <message>
        <source>running (foreign)</source>
        <translation>実行中 (外部)</translation>
    </message>
    <message>
        <source>port blocked</source>
        <translation>ポート使用中</translation>
    </message>
    <message>
        <source>failed</source>
        <translation>失敗</translation>
    </message>
    <message>
        <source>starting (slow — %1s)</source>
        <translation>起動中 (遅延 — %1 秒)</translation>
    </message>
    <message>
        <source>starting (%1s of about %2s)</source>
        <translation>起動中 (%1 秒 / 約 %2 秒)</translation>
    </message>
    <message>
        <source>starting (%1s)</source>
        <translation>起動中 (%1 秒)</translation>
    </message>
    <message>
        <source>%1s</source>
        <translation>%1 秒</translation>
    </message>
    <message>
        <source>slow — %1s</source>
        <translation>遅延 — %1 秒</translation>
    </message>
    <message>
        <source>%1s of about %2s</source>
        <translation>%1 秒 / 約 %2 秒</translation>
    </message>
    <message>
        <source>starting (slow)</source>
        <translation>起動中 (遅延)</translation>
    </message>
    <message numerus="yes">
        <source>starting, usually about %1 seconds</source>
        <translation>
            <numerusform>起動中、通常は約 %1 秒</numerusform>
        </translation>
    </message>
    <message>
        <source>no port</source>
        <translation>ポートなし</translation>
    </message>
    <message>
        <source>port %1</source>
        <translation>ポート %1</translation>
    </message>
    <message>
        <source>socket %1</source>
        <translation>ソケット %1</translation>
    </message>
    <message>
        <source>(files: %1)</source>
        <translation>(ファイル: %1)</translation>
    </message>
    <message>
        <source>(confirmed)</source>
        <translation>(確認済み)</translation>
    </message>
    <message>
        <source>(sources differ)</source>
        <translation>(情報が不一致)</translation>
    </message>
    <message>
        <source>(detected)</source>
        <translation>(検出)</translation>
    </message>
    <message>
        <source>no response</source>
        <translation>応答なし</translation>
    </message>
    <message>
        <source>HTTP %1</source>
        <translation>HTTP %1</translation>
    </message>
    <message>
        <source>%1 MB</source>
        <translation>%1 MB</translation>
    </message>
    <message>
        <source>%1 GB</source>
        <translation>%1 GB</translation>
    </message>
    <message>
        <source>CPU %1%</source>
        <translation>CPU %1%</translation>
    </message>
    <message>
        <source>%1 · %2</source>
        <translation>%1 · %2</translation>
    </message>
    <message>
        <source>not found</source>
        <translation>見つかりません</translation>
    </message>
    <message>
        <source>OK</source>
        <translation>OK</translation>
    </message>
    <message>
        <source>redirects</source>
        <translation>リダイレクト</translation>
    </message>
    <message>
        <source>refused</source>
        <translation>拒否</translation>
    </message>
    <message>
        <source>server error</source>
        <translation>サーバーエラー</translation>
    </message>
    <message>
        <source>an explicit port setting</source>
        <translation>明示的なポート設定</translation>
    </message>
    <message>
        <source>a port assignment</source>
        <translation>ポートの代入</translation>
    </message>
    <message>
        <source>a framework default</source>
        <translation>フレームワークのデフォルト</translation>
    </message>
    <message>
        <source>a PORT setting in an env file</source>
        <translation>env ファイルの PORT 設定</translation>
    </message>
    <message>
        <source>a docker-compose port mapping</source>
        <translation>docker-compose のポートマッピング</translation>
    </message>
    <message>
        <source>a local address in the README</source>
        <translation>README 内のローカルアドレス</translation>
    </message>
    <message>
        <source>Serves on the socket %1.</source>
        <translation>ソケット %1 で待ち受けます。</translation>
    </message>
    <message>
        <source>You set this port.</source>
        <translation>このポートはあなたが設定しました。</translation>
    </message>
    <message>
        <source>Last seen running on port %1.</source>
        <translation>前回はポート %1 で実行されていました。</translation>
    </message>
    <message>
        <source>Seen running on this port.</source>
        <translation>このポートで実行されていることを確認済みです。</translation>
    </message>
    <message>
        <source>Detected port %1 is from %2 (%3).</source>
        <translation>検出されたポート %1 の取得元は %2 (%3) です。</translation>
    </message>
    <message>
        <source>From %1 (%2).</source>
        <translation>取得元: %1 (%2)。</translation>
    </message>
    <message>
        <source>%1 says %2.</source>
        <translation>%1 では %2 です。</translation>
    </message>
    <message>
        <source>The site gave no HTTP answer to %1.</source>
        <translation>%1 に対して、サイトから HTTP の応答がありませんでした。</translation>
    </message>
    <message>
        <source>The site answered HTTP %1 to %2.</source>
        <translation>%2 に対するサイトの応答は HTTP %1 でした。</translation>
    </message>
    <message>
        <source>The site answered HTTP %1 (%2) to %3.</source>
        <translation>%3 に対するサイトの応答は HTTP %1 (%2) でした。</translation>
    </message>
    <message>
        <source>%1 (hidden)</source>
        <translation>%1 (非表示)</translation>
    </message>
    <message>
        <source>View output</source>
        <translation>出力を表示</translation>
    </message>
    <message>
        <source>View the output of %1</source>
        <translation>%1 の出力を表示</translation>
    </message>
    <message>
        <source>Change port…</source>
        <translation>ポートを変更…</translation>
    </message>
    <message>
        <source>Change the port of %1</source>
        <translation>%1 のポートを変更</translation>
    </message>
    <message>
        <source>Default browser</source>
        <translation>デフォルトのブラウザー</translation>
    </message>
    <message>
        <source>Start</source>
        <translation>起動</translation>
    </message>
    <message>
        <source>Stop</source>
        <translation>停止</translation>
    </message>
    <message>
        <source>Restart</source>
        <translation>再起動</translation>
    </message>
    <message>
        <source>Open</source>
        <translation>開く</translation>
    </message>
    <message>
        <source>%1 is running as its systemd service. You will be shown what is holding the socket before anything happens.</source>
        <translation>%1 は自身の systemd サービスとして実行中です。操作の前に、ソケットを使用しているものを表示します。</translation>
    </message>
    <message>
        <source>%1 is running as its systemd service. You will be shown what is holding the port before anything happens.</source>
        <translation>%1 は自身の systemd サービスとして実行中です。操作の前に、ポートを使用しているものを表示します。</translation>
    </message>
    <message>
        <source>%1 is running, but this manager did not start it. You will be shown what is holding the socket before anything happens.</source>
        <translation>%1 は実行中ですが、このアプリが起動したものではありません。操作の前に、ソケットを使用しているものを表示します。</translation>
    </message>
    <message>
        <source>%1 is running, but this manager did not start it. You will be shown what is holding the port before anything happens.</source>
        <translation>%1 は実行中ですが、このアプリが起動したものではありません。操作の前に、ポートを使用しているものを表示します。</translation>
    </message>
    <message>
        <source>This manager started %1, but cannot confirm it is what holds the port. You will be shown what holds it before anything opens.</source>
        <translation>%1 はこのアプリが起動しましたが、ポートを使用しているのがそのサーバーかどうか確認できません。開く前に、ポートを使用しているものを表示します。</translation>
    </message>
    <message>
        <source>This project serves on a unix socket, which a browser cannot open</source>
        <translation>このプロジェクトは Unix ソケットを使うため、ブラウザーでは開けません</translation>
    </message>
    <message>
        <source>Start %1</source>
        <translation>%1 を起動</translation>
    </message>
    <message>
        <source>Stop %1</source>
        <translation>%1 を停止</translation>
    </message>
    <message>
        <source>Restart %1</source>
        <translation>%1 を再起動</translation>
    </message>
    <message>
        <source>Open %1 in a browser</source>
        <translation>%1 をブラウザーで開く</translation>
    </message>
    <message>
        <source>&amp;Show this project</source>
        <translation>このプロジェクトを表示(&amp;S)</translation>
    </message>
    <message>
        <source>&amp;Hide this project</source>
        <translation>このプロジェクトを非表示(&amp;H)</translation>
    </message>
    <message>
        <source>Ask &amp;before starting again</source>
        <translation>次の起動前に確認する(&amp;B)</translation>
    </message>
    <message>
        <source>Check that the site &amp;answers</source>
        <translation>サイトの応答を確認する(&amp;A)</translation>
    </message>
    <message>
        <source>Start when I &amp;log in</source>
        <translation>ログイン時に起動する(&amp;L)</translation>
    </message>
    <message>
        <source>Change the page it &amp;checks…</source>
        <translation>確認するページを変更(&amp;C)…</translation>
    </message>
    <message>
        <source>Change the &amp;port…</source>
        <translation>ポートを変更(&amp;P)…</translation>
    </message>
    <message>
        <source>&amp;Unix socket…</source>
        <translation>Unix ソケット(&amp;U)…</translation>
    </message>
    <message>
        <source>Start co&amp;mmand…</source>
        <translation>起動コマンド(&amp;M)…</translation>
    </message>
    <message>
        <source>Custom ac&amp;tions…</source>
        <translation>カスタムアクション(&amp;T)…</translation>
    </message>
    <message>
        <source>View &amp;output</source>
        <translation>出力を表示(&amp;O)</translation>
    </message>
    <message>
        <source>Browser for %1</source>
        <translation>%1 用のブラウザー</translation>
    </message>
    <message>
        <source>%1, %3, named %2</source>
        <translation>%1、%3、名前は %2</translation>
    </message>
    <message>
        <source>&amp;Show window</source>
        <translation>ウィンドウを表示(&amp;S)</translation>
    </message>
    <message>
        <source>&amp;Hide window</source>
        <translation>ウィンドウを隠す(&amp;H)</translation>
    </message>
    <message>
        <source>Stop &amp;all servers...</source>
        <translation>すべてのサーバーを停止(&amp;A)...</translation>
    </message>
    <message>
        <source>Still running in the tray</source>
        <translation>トレイで動作を続けています</translation>
    </message>
    <message>
        <source>Local Web Server Manager keeps watching your projects. Click its tray icon to bring the window back, or choose Quit from the icon&apos;s menu to close it.</source>
        <translation>Local Web Server Manager は引き続きプロジェクトを見守ります。トレイアイコンをクリックするとウィンドウが再び開きます。終了するには、アイコンのメニューから「終了」を選んでください。</translation>
    </message>
    <message>
        <source>Some projects did not start</source>
        <translation>起動しなかったプロジェクトがあります</translation>
    </message>
    <message>
        <source>A server stopped</source>
        <translation>サーバーが停止しました</translation>
    </message>
    <message>
        <source>No projects running</source>
        <translation>実行中のプロジェクトはありません</translation>
    </message>
    <message>
        <source>1 project running</source>
        <translation>1 件のプロジェクトを実行中</translation>
    </message>
    <message numerus="yes">
        <source>%1 projects running</source>
        <translation>
            <numerusform>%1 件のプロジェクトを実行中</numerusform>
        </translation>
    </message>
</context>
<context>
    <name>QuestionDialog</name>
    <message>
        <source>the word “%1”</source>
        <translation>「%1」の文字</translation>
    </message>
    <message>
        <source>the window background</source>
        <translation>ウィンドウの背景</translation>
    </message>
    <message>
        <source>the background of menus, lists and text boxes</source>
        <translation>メニュー、一覧、入力欄の背景</translation>
    </message>
    <message>
        <source>the striped-row background</source>
        <translation>縞模様の行の背景</translation>
    </message>
    <message>
        <source>ordinary text</source>
        <translation>通常の文字</translation>
    </message>
    <message>
        <source>quiet text</source>
        <translation>控えめな文字</translation>
    </message>
    <message>
        <source>the highlight colour</source>
        <translation>強調色</translation>
    </message>
    <message>
        <source>the soft highlight colour</source>
        <translation>淡い強調色</translation>
    </message>
    <message>
        <source>attention text</source>
        <translation>注意を引く文字</translation>
    </message>
    <message>
        <source>the outline colour</source>
        <translation>枠線の色</translation>
    </message>
    <message>
        <source>%1 and %2 look too alike</source>
        <translation>%1と%2の見分けがつきにくくなっています</translation>
    </message>
    <message>
        <source>selected text</source>
        <translation>選択中の文字</translation>
    </message>
    <message>
        <source>the focus outline</source>
        <translation>フォーカスの枠線</translation>
    </message>
    <message>
        <source>%1 on %2: %3 to 1, needs %4 to 1</source>
        <translation>%2に対する%1: コントラスト比 %3:1 (%4:1 以上が必要)</translation>
    </message>
    <message>
        <source>It replaces the theme “%1” you already have.</source>
        <translation>すでにあるテーマ「%1」を置き換えます。</translation>
    </message>
    <message>
        <source>It replaces the file “%1” in the app&apos;s themes folder. That file cannot be used as it is, and may be your only copy.</source>
        <translation>アプリのテーマフォルダーにあるファイル「%1」を置き換えます。そのファイルは今のままでは使用できませんが、唯一のコピーかもしれません。</translation>
    </message>
    <message>
        <source>Some of its colours are hard to read together:</source>
        <translation>一部の色の組み合わせが読みにくくなっています:</translation>
    </message>
    <message>
        <source>If you cannot read the window afterwards, press Ctrl+Shift+T. It brings Midnight back.</source>
        <translation>インポート後にウィンドウの文字が読めなくなったら、Ctrl+Shift+T を押してください。Midnight に戻ります。</translation>
    </message>
    <message>
        <source>Import a theme</source>
        <translation>テーマをインポート</translation>
    </message>
    <message>
        <source>Import the theme “%1”?</source>
        <translation>テーマ「%1」をインポートしますか?</translation>
    </message>
    <message>
        <source>&amp;Import</source>
        <translation>インポート(&amp;I)</translation>
    </message>
    <message>
        <source>&amp;Cancel</source>
        <translation>キャンセル(&amp;C)</translation>
    </message>
    <message>
        <source>They bring a theme of their own, “%1”.</source>
        <translation>独自のテーマ「%1」も含まれています。</translation>
    </message>
    <message>
        <source>&amp;Yes</source>
        <translation>はい(&amp;Y)</translation>
    </message>
    <message>
        <source>&amp;No</source>
        <translation>いいえ(&amp;N)</translation>
    </message>
    <message>
        <source>&amp;Close</source>
        <translation>閉じる(&amp;C)</translation>
    </message>
    <message>
        <source>Theme not imported</source>
        <translation>テーマをインポートしていません</translation>
    </message>
    <message>
        <source>This file cannot be used as a theme. Nothing has changed.</source>
        <translation>このファイルはテーマとして使用できません。何も変更していません。</translation>
    </message>
    <message>
        <source>The theme was not imported. Nothing has changed.</source>
        <translation>テーマをインポートしませんでした。何も変更していません。</translation>
    </message>
    <message>
        <source>Theme not saved</source>
        <translation>テーマを保存していません</translation>
    </message>
    <message>
        <source>The theme was not saved to a file.</source>
        <translation>テーマをファイルに保存しませんでした。</translation>
    </message>
    <message>
        <source>Theme not removed</source>
        <translation>テーマを削除していません</translation>
    </message>
    <message>
        <source>Nothing was removed.</source>
        <translation>何も削除していません。</translation>
    </message>
    <message>
        <source>How to make a theme</source>
        <translation>テーマの作り方</translation>
    </message>
    <message>
        <source>No browser opened. The guide is at this address:</source>
        <translation>ブラウザーを開けませんでした。ガイドのアドレスはこちらです:</translation>
    </message>
    <message>
        <source>You are using it now. Midnight will be used instead.</source>
        <translation>現在使用中のテーマです。代わりに Midnight を使用します。</translation>
    </message>
    <message>
        <source>This file may be your only copy, so it goes to the desktop&apos;s bin, where you can get it back.</source>
        <translation>このファイルは唯一のコピーかもしれないため、デスクトップのゴミ箱に移動します。必要なら元に戻せます。</translation>
    </message>
    <message>
        <source>This deletes the app&apos;s own copy. A file you imported it from stays where it is.</source>
        <translation>アプリ内のコピーを削除します。インポート元のファイルはそのまま残ります。</translation>
    </message>
    <message>
        <source>Remove a theme</source>
        <translation>テーマを削除</translation>
    </message>
    <message>
        <source>Remove “%1”?</source>
        <translation>「%1」を削除しますか?</translation>
    </message>
    <message>
        <source>&amp;Remove</source>
        <translation>削除(&amp;R)</translation>
    </message>
    <message>
        <source>Details</source>
        <translation>詳細</translation>
    </message>
    <message>
        <source>There is more below. Scroll down to read it.</source>
        <translation>続きがあります。下にスクロールしてお読みください。</translation>
    </message>
    <message>
        <source>Unsaved changes</source>
        <translation>保存していない変更</translation>
    </message>
    <message>
        <source>Leave without saving?</source>
        <translation>保存せずに閉じますか?</translation>
    </message>
    <message>
        <source>What you changed in this window will be lost.</source>
        <translation>このウィンドウで変更した内容は失われます。</translation>
    </message>
    <message>
        <source>Discard changes</source>
        <translation>変更を破棄</translation>
    </message>
    <message>
        <source>Keep editing</source>
        <translation>編集を続ける</translation>
    </message>
</context>
<context>
    <name>SettingsDialog</name>
    <message>
        <source>Preferences</source>
        <translation>環境設定</translation>
    </message>
    <message>
        <source>&amp;Scan these folders:</source>
        <translation>スキャンするフォルダー(&amp;S):</translation>
    </message>
    <message>
        <source>Check &amp;how often:</source>
        <translation>確認の間隔(&amp;H):</translation>
    </message>
    <message>
        <source>Keep at most this much &amp;log:</source>
        <translation>ログの上限サイズ(&amp;L):</translation>
    </message>
    <message>
        <source>&amp;Add...</source>
        <translation>追加(&amp;A)...</translation>
    </message>
    <message>
        <source>&amp;Remove</source>
        <translation>削除(&amp;R)</translation>
    </message>
    <message>
        <source>Single-&amp;key shortcuts: / to filter, 1 to 9 to jump</source>
        <translation>1 つのキーだけで使うショートカット(&amp;K): / で絞り込み、1～9 で移動</translation>
    </message>
    <message>
        <source>Check for &amp;updates when the app starts</source>
        <translation>アプリの起動時に更新を確認する(&amp;U)</translation>
    </message>
    <message>
        <source>Start &amp;when I log in, waiting in the tray</source>
        <translation>ログイン時にアプリを起動し、トレイで待機する(&amp;W)</translation>
    </message>
    <message>
        <source> ms</source>
        <translation> ms</translation>
    </message>
    <message>
        <source> MiB</source>
        <translation> MiB</translation>
    </message>
    <message>
        <source>Folders to scan for projects</source>
        <translation>プロジェクトをスキャンするフォルダー</translation>
    </message>
    <message>
        <source>Lines in the output that count as &amp;errors:</source>
        <translation>エラーとみなす出力の行(&amp;E):</translation>
    </message>
    <message>
        <source>Error markers</source>
        <translation>エラーとみなす語</translation>
    </message>
    <message>
        <source>One per line. A line of output containing one, exactly as typed, counts as an error; so does a non-zero exit.</source>
        <translation>1 行に 1 つ入力します。入力した文字列をそのまま含む出力の行をエラーとみなします。0 以外の終了コードもエラーとみなします。</translation>
    </message>
    <message>
        <source>La&amp;nguage:</source>
        <translation>言語(&amp;N):</translation>
    </message>
    <message>
        <source>The translations were made by a machine and may have mistakes. Please report one at %1</source>
        <translation>翻訳は機械で作成されたため、誤りが含まれている可能性があります。誤りを見つけたら、こちらから報告してください: %1</translation>
    </message>
    <message>
        <source>Cop&amp;y address</source>
        <translation>アドレスをコピー(&amp;Y)</translation>
    </message>
    <message>
        <source>Language of the app</source>
        <translation>アプリの言語</translation>
    </message>
    <message>
        <source>Follow system</source>
        <translation>システムに合わせる</translation>
    </message>
    <message>
        <source>%1 (not in this version)</source>
        <translation>%1 (このバージョンにはありません)</translation>
    </message>
    <message>
        <source>Choose a folder to scan</source>
        <translation>スキャンするフォルダーを選択</translation>
    </message>
    <message>
        <source>%1 was not added: %2.</source>
        <translation>%1 を追加しませんでした: %2。</translation>
    </message>
    <message numerus="yes">
        <source>Keep it to %1 lines or fewer.</source>
        <translation>
            <numerusform>%1 行以内にしてください。</numerusform>
        </translation>
    </message>
    <message numerus="yes">
        <source>Keep each line to %1 characters or fewer.</source>
        <translation>
            <numerusform>1 行を %1 文字以内にしてください。</numerusform>
        </translation>
    </message>
    <message>
        <source>A line has a tab or other control character in it.</source>
        <translation>タブなどの制御文字を含む行があります。</translation>
    </message>
</context>
<context>
    <name>StartCommandDialog</name>
    <message>
        <source>Start command for %1</source>
        <translation>%1 の起動コマンド</translation>
    </message>
    <message>
        <source>None found</source>
        <translation>見つかりませんでした</translation>
    </message>
    <message>
        <source>Detected command</source>
        <translation>検出されたコマンド</translation>
    </message>
    <message>
        <source>Your command</source>
        <translation>指定するコマンド</translation>
    </message>
    <message>
        <source>&amp;Use the detected command</source>
        <translation>検出されたコマンドを使う(&amp;U)</translation>
    </message>
    <message>
        <source>D&amp;etected command</source>
        <translation>検出されたコマンド(&amp;E)</translation>
    </message>
    <message>
        <source>&amp;Your command</source>
        <translation>指定するコマンド(&amp;Y)</translation>
    </message>
    <message>
        <source>Run in the project&apos;s folder without a shell; quotes group words, as in a terminal. It must run a file in the folder, as ./serve.sh or python3 app.py do, be npm start, npm run with a script name (or pnpm run, yarn run or bun run), be make with a target, or be a web framework&apos;s own serve command, such as python3 manage.py runserver, hugo server or php -S localhost:8000. For a project with a Docker Compose file it can be docker compose up. A port set with Change port… replaces the one in a php -S command.</source>
        <translation>プロジェクトのフォルダーで、シェルを介さずに実行します。ターミナルと同じように、引用符で語をまとめられます。使えるのは、./serve.sh や python3 app.py のようにフォルダー内のファイルを実行するもの、npm start、npm run とスクリプト名 (pnpm run、yarn run、bun run も可)、make とターゲット、または python3 manage.py runserver、hugo server、php -S localhost:8000 のような Web フレームワーク独自のサーバー起動コマンドです。Docker Compose ファイルがあるプロジェクトでは docker compose up も使えます。php -S コマンドのポートは、「ポートを変更…」で設定したポートに置き換えられます。</translation>
    </message>
    <message>
        <source>The service %1 starts this project. If you give a command here, the app runs your command instead.</source>
        <translation>このプロジェクトはサービス %1 が起動します。ここでコマンドを指定すると、代わりにそのコマンドを実行します。</translation>
    </message>
    <message>
        <source>Type a command, or choose Use the detected command.</source>
        <translation>コマンドを入力するか、「検出されたコマンドを使う」を選んでください。</translation>
    </message>
    <message>
        <source>The command cannot be used: %1.</source>
        <translation>このコマンドは使用できません: %1。</translation>
    </message>
    <message>
        <source>The app can only run a command that names a file in the project&apos;s folder, such as ./serve.sh or python3 app.py, npm start, npm run, pnpm run, yarn run or bun run with a script name, make with a target where the folder holds a makefile, a web framework&apos;s own serve command, such as python3 manage.py runserver, or docker compose up where the folder holds a Compose file. After python3 app.py, npm run dev or make serve it takes no further options. For anything else, put the command in a file called start.sh in the folder and type ./start.sh here.</source>
        <translation>実行できるのは、./serve.sh や python3 app.py のようにプロジェクトのフォルダー内のファイルを指定したコマンド、npm start、スクリプト名を付けた npm run、pnpm run、yarn run、bun run、makefile があるフォルダーでの make とターゲット、python3 manage.py runserver のような Web フレームワーク独自のサーバー起動コマンド、Compose ファイルがあるフォルダーでの docker compose up だけです。python3 app.py、npm run dev、make serve の後にオプションは付けられません。それ以外の場合は、フォルダー内の start.sh というファイルにコマンドを書き、ここに ./start.sh と入力してください。</translation>
    </message>
    <message>
        <source>The command cannot be used: %1</source>
        <translation>このコマンドは使用できません: %1</translation>
    </message>
</context>
<context>
    <name>Startup</name>
    <message>
        <source>The theme %1 is not in this version, so the default is used.</source>
        <translation>テーマ %1 はこのバージョンにないため、デフォルトを使用します。</translation>
    </message>
    <message>
        <source>The text size cannot be changed on this desktop.</source>
        <translation>このデスクトップでは文字サイズを変更できません。</translation>
    </message>
    <message>
        <source>Kept in the folder list, where they were added by hand: %1.</source>
        <translation>手動で追加されたため、フォルダーの一覧に残しました: %1。</translation>
    </message>
    <message>
        <source>Left out of the folder list, where they were removed by hand: %1.</source>
        <translation>手動で削除されたため、フォルダーの一覧に加えませんでした: %1。</translation>
    </message>
    <message>
        <source>Settings could not be saved: %1</source>
        <translation>設定を保存できませんでした: %1</translation>
    </message>
    <message>
        <source>Settings saved, but may not survive a crash: %1</source>
        <translation>設定を保存しましたが、クラッシュすると失われる可能性があります: %1</translation>
    </message>
    <message>
        <source>Its theme could not be stored, so yours was not changed: %1</source>
        <translation>プロファイルのテーマを保存できなかったため、現在のテーマを変更していません: %1</translation>
    </message>
    <message>
        <source>Preferences loaded.</source>
        <translation>環境設定を読み込みました。</translation>
    </message>
    <message>
        <source>Preferences not changed.</source>
        <translation>環境設定は変更していません。</translation>
    </message>
    <message>
        <source>Scan folders added: %1.</source>
        <translation>スキャンするフォルダーを追加しました: %1。</translation>
    </message>
    <message>
        <source>Not added, missing here or unusable: %1.</source>
        <translation>追加していません (このコンピューターにないか、使用できません): %1。</translation>
    </message>
    <message>
        <source>Not added, did not answer in time: %1.</source>
        <translation>追加していません (時間内に応答がありませんでした): %1。</translation>
    </message>
    <message numerus="yes">
        <source>Not added, past the limit of %1 scan folders: %2.</source>
        <translation>
            <numerusform>追加していません (スキャンするフォルダーは %1 個までです): %2。</numerusform>
        </translation>
    </message>
    <message>
        <source>Looking for projects...</source>
        <translation>プロジェクトを探しています...</translation>
    </message>
    <message>
        <source>No folder chosen. Choose one in Preferences, then press Rescan.</source>
        <translation>フォルダーが選択されていません。環境設定で選んでから「再スキャン」を押してください。</translation>
    </message>
    <message>
        <source>The chosen folder could not be remembered, so the next start will ask for it again: %1</source>
        <translation>選択したフォルダーを保存できなかったため、次回の起動時にもう一度お尋ねします: %1</translation>
    </message>
    <message>
        <source>Choose the folder that holds your projects</source>
        <translation>プロジェクトが入っているフォルダーを選択</translation>
    </message>
    <message>
        <source>Restore the project list?</source>
        <translation>プロジェクト一覧を復元しますか?</translation>
    </message>
    <message>
        <source>Your project list could not be read. A backup saved on %1 is available. Restore it? The file that could not be read will be kept beside it.</source>
        <translation>プロジェクト一覧を読み取れませんでした。%1 に保存されたバックアップがあります。復元しますか? 読み取れなかったファイルは同じ場所に残します。</translation>
    </message>
</context>
<context>
    <name>UpdateDialog</name>
    <message>
        <source>Update</source>
        <translation>更新</translation>
    </message>
    <message>
        <source>Version %1 is available. You have %2.</source>
        <translation>バージョン %1 を利用できます。現在のバージョンは %2 です。</translation>
    </message>
    <message>
        <source>What&apos;s new</source>
        <translation>新機能</translation>
    </message>
    <message>
        <source>Download progress</source>
        <translation>ダウンロードの進行状況</translation>
    </message>
    <message>
        <source>&amp;Update now</source>
        <translation>今すぐ更新(&amp;U)</translation>
    </message>
    <message>
        <source>&amp;Skip this version</source>
        <translation>このバージョンをスキップ(&amp;S)</translation>
    </message>
    <message>
        <source>&amp;Later</source>
        <translation>後で(&amp;L)</translation>
    </message>
    <message>
        <source>&amp;Cancel</source>
        <translation>キャンセル(&amp;C)</translation>
    </message>
    <message>
        <source>Version %1</source>
        <translation>バージョン %1</translation>
    </message>
    <message>
        <source>No notes were published for this version.</source>
        <translation>このバージョンの変更内容は公開されていません。</translation>
    </message>
    <message>
        <source>Versions after %1 and before %2 are not listed here. Their notes are on the app&apos;s releases page on GitHub.</source>
        <translation>%1 より後で %2 より前のバージョンは、ここには表示していません。変更内容は GitHub にあるこのアプリのリリースページで確認できます。</translation>
    </message>
    <message>
        <source>Installing the update. The app then reopens.</source>
        <translation>更新をインストールしています。完了後にアプリを開き直します。</translation>
    </message>
    <message>
        <source>The update is installed. The app is about to reopen.</source>
        <translation>更新をインストールしました。まもなくアプリを開き直します。</translation>
    </message>
    <message>
        <source>This download couldn&apos;t be proved to come from the app&apos;s author, so it was not installed.</source>
        <translation>ダウンロードしたファイルがアプリの作者によるものと証明できなかったため、インストールしませんでした。</translation>
    </message>
    <message>
        <source>The app can&apos;t replace itself in %1.</source>
        <translation>%1 にあるアプリを新しいものに置き換えられません。</translation>
    </message>
    <message>
        <source>The update couldn&apos;t be written: %1</source>
        <translation>更新を書き込めませんでした: %1</translation>
    </message>
    <message>
        <source>The download didn&apos;t finish.</source>
        <translation>ダウンロードが完了しませんでした。</translation>
    </message>
</context>
</TS>
