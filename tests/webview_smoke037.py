"""Hidden native Windows WebView2 smoke, using only synthetic data and a temporary profile."""

from pathlib import Path
import tempfile
import time

import agent_app as app
import webview


def main():
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp).resolve()
        b=app.Backend(root/'data',root)
        webview.settings['ALLOW_FILE_URLS']=False
        webview.settings['ALLOW_DOWNLOADS']=False
        win=webview.create_window('Local Agent 0.4.1 isolated smoke',html=app.HTML,js_api=app.DesktopBridge(b),
                                  hidden=True,width=800,height=650,background_color='#14171c')
        b.window=win
        result=[]
        def inspect():
            try:
                limit=time.monotonic()+13
                while not b.ui_ready and time.monotonic()<limit:
                    time.sleep(.1)
                if not b.ui_ready:
                    raise RuntimeError('WebView2 did not initialize the local bridge')
                values=win.evaluate_js("[document.getElementById('version').textContent, document.documentElement.lang]")
                if not values[0].startswith('0.4.1') or values[1]!='ru':
                    raise RuntimeError(f'Unexpected UI state: {values}')
                result.append(values)
            except Exception as error:
                result.append(error)
            finally:
                win.destroy()
        webview.start(inspect,gui='edgechromium',debug=False,storage_path=str(root/'profile'),private_mode=True)
        if not result or isinstance(result[0],Exception):
            raise RuntimeError(f'Native WebView2 probe failed: {result}')
        print('Native WebView2 PASS: loaded HTML, bridge state and ready acknowledgement')


if __name__=='__main__':
    main()
