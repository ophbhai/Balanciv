# Balanciv Master Working Map

```mermaid
flowchart LR
    B0["B0 Trust/Quarantine"] --> B1["B1 Router"]
    B1 --> B2["B2 Digital Adapters"]
    B1 --> SOCR["S-OCR (O0-O10)"]
    B2 --> B3["B3 Grid/Rescue"]
    SOCR --> B3
    B3 --> B4["B4 Semantic Compiler"]
    B4 --> B5["B5 Mapping v2"]
    B5 --> B6["B6 Workspace/Stitcher"]
    B6 --> B7["B7 Verify Suites"]
    B7 --> B8["B8 Exports (Gate)"]
    B6 --> B9["B9 Assurance/Sign-off"]
    B9 -. opt-in anon .-> B10["B10 Learning Loop"]
```
