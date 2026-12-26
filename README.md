# 한글 뷰어 (HwpViewer)

휴대폰에서 한글 문서(.hwp, .hwpx)를 여는 안드로이드 앱입니다.

## 할 수 있는 것

- 휴대폰에 있는 한글 문서를 이 앱으로 바로 엽니다.
- 문서를 PDF로 바꿔서 원본 모양에 가깝게 보여 줍니다.
- PDF로 바꾸지 못하면 .hwpx 파일은 앱이 글과 표를 직접 읽어서 보여 줍니다.

## 신경 쓴 점

- 문서에 개인정보가 있을 수 있어서, 변환이 끝나면 서버에 올라온 원본을 바로 지웁니다.
- 변환이 오래 걸리면 기다리기만 하지 않고 다른 방법으로 엽니다.

## 만드는 방법

- 앱: React Native, TypeScript
- 변환 서버: Node.js, Express
- 변환 프로그램: 한컴오피스 또는 LibreOffice

## 실행하기

Node.js 22.11 이상과 안드로이드 개발 환경이 필요합니다.

```
npm install
npm run server
npm start
npm run android
```

PC에 연결한 휴대폰에서 변환 서버를 쓰려면 아래 명령을 한 번 실행합니다.

```
adb reverse tcp:3000 tcp:3000
```

LibreOffice로 변환하려면 환경 변수 `DOCUMENT_CONVERTER_ENGINE`을 `libreoffice`로 설정합니다.

## 아직 안 되는 것

- .hwp 파일은 변환 서버가 켜져 있어야 열립니다.
- 직접 읽는 방식에서는 그림이 보이지 않습니다.

만든 사람: AI·코딩 강사 김수현
