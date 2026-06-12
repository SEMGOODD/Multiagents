import asyncio
from scenarios.code_review_pipeline import run_code_review

async def main():
    result = await run_code_review(
        student_id='etudiant_test',
        file_path='/tmp/bad_code.py',
    )
    print('--- Historique ---')
    for step in result['history']:
        print(' ', step)
    print()
    print('--- Rapport ---')
    print(result['report'])
    print()
    print('--- Code amélioré ---')
    print(result['improved_code'])

asyncio.run(main())