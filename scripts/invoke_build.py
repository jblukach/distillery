import json
import subprocess
import tempfile
from pathlib import Path


def main():
    with tempfile.TemporaryDirectory() as directory:
        response_path = Path(directory) / 'response.json'
        result = subprocess.run(
            [
                'aws', 'lambda', 'invoke',
                '--function-name', 'distillerybuild',
                '--region', 'us-east-2',
                '--cli-read-timeout', '960',
                '--output', 'json',
                str(response_path),
            ],
            check=True,
            stdout=subprocess.PIPE,
            text=True,
        )
        metadata = json.loads(result.stdout)
        response = response_path.read_text(encoding='utf-8')
        if metadata.get('StatusCode') != 200 or metadata.get('FunctionError'):
            raise SystemExit(f'Builder invocation failed: {metadata}\n{response}')
        if json.loads(response).get('updated') is not True:
            raise SystemExit(f'Builder did not deploy: {response}')
        print(response)


if __name__ == '__main__':
    main()
